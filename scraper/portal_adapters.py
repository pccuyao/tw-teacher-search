"""
Tier 0 官方中央與各縣市教師甄選彙整平台擷取器（v4.1 多分頁高召回＋精準校名歸屬版）。

支援 11 大官方中央與縣市教師甄選／學校公告平臺：
1. 教育部國教署國中小代理代課教師人才庫（全國，限台灣 IP）
2. 教育部全國高級中等以下學校教師選聘網（全國，限台灣 IP）
3. 桃園市代理代課教師甄選公告服務網（桃園市，限台灣 IP）
4. 臺中市政府教育局甄選介聘公告專區（多分頁 1~6 頁）
5. 臺南市代課人力銀行 104.tn.edu.tw（ASP.NET PostBack 多分頁 1~9 頁）
6. 新竹市教育網教師甄選公告（pS/pF/jS/jF 全 4 類＋精準解析學校欄與科目欄）
7. 彰化縣甄選介聘天地（國小 boe_bb11 + 國中 boe_bb12）
8. 屏東縣政府各級學校公告系統（Ajax 多分頁 0~4 頁＋精準學校欄與日期）
9. 嘉義縣教育資訊網「人事選聘」專區（ncsn=4 多分頁 1~5 頁）
10. 花蓮縣政府教育處學校公告（多分頁 1~5 頁）
11. 雲林縣教育網教師甄選介聘專區（News.aspx?n=101459）
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin

import warnings
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)
try:
    from bs4 import XMLParsedAsHTMLWarning

    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
except ImportError:
    pass

from .classifier import (
    clean_announcement_title,
    infer_levels_from_text,
    is_teacher_recruitment_text,
    normalize_text,
)
from .http_engine import PoliteHttpEngine
from .models import Announcement, CrawlStatus, School

DATE_IN_ROW_RE = re.compile(r"((?:20\d{2}|1[01]\d)[/\-\.]\d{1,2}[/\-\.]\d{1,2})")
OVERSEAS_SCHOOL_RE = re.compile(r"([\u4e00-\u9fff]{2,10}(?:臺商|台商)(?:子弟|子女)學校|海外臺灣學校)")

# 常見大學附小／附中／實中簡稱對照
COMMON_SCHOOL_ALIASES: Dict[str, str] = {
    "清大附小": "清華大學附設實驗國小",
    "竹科實中": "新竹科學園區實驗高中",
    "竹科實中國小部": "新竹科學園區實驗高中",
    "竹科實中雙語部": "新竹科學園區實驗高中",
    "南科實中": "南科國際實驗高中",
    "中科實中": "中科實驗高中",
    "高科實中": "高科實驗高中",
    "屏科實中": "屏科實驗高中",
    "嘉科實中": "嘉科實驗高中",
    "師大附中": "臺灣師範大學附屬高中",
    "高師大附中": "高雄師範大學附屬高中",
    "政大附中": "政治大學附屬高中",
    "中大壢中": "中央大學附屬中壢高中",
    "興大附中": "中興大學附屬高中",
    "興大附農": "中興大學附屬臺中高級農業職業學校",
    "彰師附工": "彰化師範大學附屬高級工業職業學校",
    "北科大附工": "臺北科技大學附屬桃園農工高級中等學校",
    "海大附中": "臺灣海洋大學附屬基隆海事高級中等學校",
    "南大附小": "臺南大學附設實驗國小",
    "南大附中": "臺南大學附屬高中",
    "國北教大實小": "臺北教育大學附設實驗國小",
    "市大附小": "臺北市立大學附設實驗國小",
    "中教大實小": "臺中教育大學附設實驗國小",
    "屏大附小": "屏東大學附設實驗國小",
    "東大附小": "臺東大學附設實驗國小",
    "東華附小": "東華大學附設實驗國小",
    "嘉大附小": "嘉義大學附設實驗國小",
}


@dataclass
class PortalStatus:
    name: str
    city: str
    url: str
    status: CrawlStatus
    count: int = 0
    note: str = ""


class SchoolIndex:
    """用校名簡稱、全稱與常見別名快速反查 list.txt 中的學校官方網址、公私立與級別。"""

    def __init__(self, schools: List[School]) -> None:
        self.schools = schools
        self.by_code: Dict[str, School] = {}
        self.by_norm: Dict[str, School] = {}
        self.by_city_short: Dict[Tuple[str, str], School] = {}
        self.short_counts: Dict[str, int] = {}
        for s in schools:
            if s.code:
                self.by_code[str(s.code).strip()] = s
            n1 = self._norm(s.name)
            self.by_norm[n1] = s
            short = self._short(s.name)
            self.by_city_short[(s.city.replace("台", "臺"), short)] = s
            self.short_counts[short] = self.short_counts.get(short, 0) + 1
            if short not in self.by_norm:
                self.by_norm[short] = s

        # 建立常用附小／附中／實中簡稱索引
        for alias, target in COMMON_SCHOOL_ALIASES.items():
            t_short = self._short(target)
            for s in schools:
                if t_short in self._short(s.name) or target.replace("台", "臺") in self._short(s.name):
                    self.by_norm[alias] = s
                    self.by_city_short[(s.city.replace("台", "臺"), alias)] = s
                    break

    @staticmethod
    def _norm(name: str) -> str:
        s = normalize_text(name).replace("台", "臺").strip()
        for prefix in ("國立", "市立", "縣立", "私立", "財團法人"):
            s = s.replace(prefix, "")
        return s

    @staticmethod
    def _short(name: str) -> str:
        s = normalize_text(name).replace("台", "臺").strip()
        s = re.sub(r"^(?:[\u4e00-\u9fff]{2,3}[縣市])?(?:國立|市立|縣立|私立|財團法人|立)*", "", s)
        s = re.sub(r"^(?:[\u4e00-\u9fff]{1,3}[區鄉鎮市])?", "", s)
        for prefix in ("國立", "市立", "縣立", "私立", "財團法人"):
            s = s.replace(prefix, "")
        s = s.replace("國民小學", "國小").replace("國民中學", "國中")
        s = s.replace("高級中等學校", "高中").replace("高級中學", "高中")
        s = s.replace("高級工業職業學校", "高工").replace("高級商業職業學校", "高商")
        s = s.replace("國民中小學", "國中小")
        return s.strip()

    def lookup(self, text: str, city: str = "") -> Optional[School]:
        if not text:
            return None
        nt = normalize_text(text).replace("台", "臺")
        city_n = city.replace("台", "臺")

        # 1. 先試完整短名精確命中
        short = self._short(nt)
        if short in COMMON_SCHOOL_ALIASES and short in self.by_norm:
            return self.by_norm[short]
        if city_n and (city_n, short) in self.by_city_short:
            return self.by_city_short[(city_n, short)]
        if short in self.by_norm and (not city_n or self.short_counts.get(short, 0) == 1):
            return self.by_norm[short]

        # 2. 檢查常用附小／實中別名是否出現在標題中
        for alias in COMMON_SCHOOL_ALIASES:
            if alias in nt and alias in self.by_norm:
                return self.by_norm[alias]

        # 3. 從長標題抽取縣市＋校名片段
        m_city = re.search(r"(臺北市|新北市|桃園市|臺中市|臺南市|高雄市|基隆市|新竹市|嘉義市|新竹縣|苗栗縣|彰化縣|南投縣|雲林縣|嘉義縣|屏東縣|宜蘭縣|花蓮縣|臺東縣|澎湖縣|金門縣|連江縣)", nt)
        eff_city = m_city.group(1) if m_city else city_n

        for m in re.finditer(
            r"([\u4e00-\u9fff]{2,18}(?:實驗教育學校|實驗中學|附設國民中學|附設國民小學|附設國中|附設國小|附設小學|國民中小學|國民小學|國民中學|高級中等學校|高級中學|高級工業職業學校|高級商業職業學校|國中小|中小學|國小|國中|高中|高職|高工|高商|農工|商工|家商|實中|附中|附小|實小|女中|特殊教育學校))",
            nt,
        ):
            raw_cand = m.group(1)
            # 去掉前綴動詞如「轉知」「公告」「檢送」
            raw_cand = re.sub(r"^(?:轉知|公告|檢送|有關|本縣|本市|誠徵|急徵)+", "", raw_cand)
            cand = self._short(raw_cand)
            if len(cand) < 3:
                continue
            if eff_city and (eff_city, cand) in self.by_city_short:
                return self.by_city_short[(eff_city, cand)]
            if cand in self.by_norm:
                # 若未指定縣市且該校名全台唯一，直接命中；或無更好的縣市比對時採用
                if self.short_counts.get(cand, 0) == 1 or not eff_city:
                    return self.by_norm[cand]
        return None


def reattribute_cross_school(ann: Announcement, index: SchoolIndex) -> Announcement:
    """
    修正「跨校轉載／縣府聯播」導致的校名錯植（例如雲林縣四湖國中首頁聯播文昌國小徵才），
    並自動補齊缺漏的學校官網、縣市、公私立與學制級別：
    - 若標題明確指名「他校」且該校存在於 3,901 校名錄中，自動將校名、官網、縣市、級別與公私立改歸屬至真正的招考學校！
    - 若標題指名海外臺商學校（不在台灣 3,901 校中），避免誤歸於轉載之本地國中小。
    - 若已有校名但缺少學校官網／公私立／級別，自動以名錄補齊。
    """
    ann.title = clean_announcement_title(ann.title)
    nt = ann.title.replace("台", "臺")

    # 1. 海外臺商學校特例（例如「東莞台商子弟學校」）
    m_ov = OVERSEAS_SCHOOL_RE.search(nt)
    if m_ov:
        ann.school_name = m_ov.group(1)
        ann.city = "海外臺校"
        ann.ownership = "私立"
        ann.levels = infer_levels_from_text(nt, m_ov.group(1)) or ["高中", "國中", "國小"]
        return ann

    # 2. 嘗試從標題解析真正招考學校
    title_school = index.lookup(nt, ann.city)

    if not ann.school_name:
        if title_school:
            ann.school_name = title_school.name
            ann.school_url = title_school.url
            ann.city = title_school.city
            ann.ownership = title_school.ownership
            ann.levels = list(title_school.levels)
        return ann

    if title_school:
        cur_short = index._short(ann.school_name)
        new_short = index._short(title_school.name)
        if cur_short and new_short and cur_short != new_short:
            # 避免誤判同一校的簡稱/附屬關係（例如「臺中市立大甲高中」與「大甲高中」）
            if cur_short not in new_short and new_short not in cur_short:
                ann.school_name = title_school.name
                ann.school_url = title_school.url
                ann.city = title_school.city
                ann.ownership = title_school.ownership
                ann.levels = list(title_school.levels)
                if "轉載歸屬修正" not in ann.cms_detected:
                    ann.cms_detected = f"{ann.cms_detected}(轉載歸屬修正)"
                return ann

    # 3. 若已有校名但缺官網／公私立／縣市／級別，回查名錄補齊提升信度
    if not ann.school_url or not ann.ownership or not ann.city or not ann.levels:
        matched_cur = index.lookup(ann.school_name, ann.city) or title_school
        if matched_cur:
            if not ann.school_url:
                ann.school_url = matched_cur.url
            if not ann.city:
                ann.city = matched_cur.city
            if not ann.ownership:
                ann.ownership = matched_cur.ownership
            if not ann.levels:
                ann.levels = list(matched_cur.levels)
    return ann


def _enrich_from_index(ann: Announcement, index: SchoolIndex) -> Announcement:
    ann.title = clean_announcement_title(ann.title)
    s = index.lookup(ann.school_name, ann.city) if ann.school_name else None
    if not s:
        s = index.lookup(ann.title, ann.city)
    if s:
        ann.school_name = s.name
        ann.school_url = s.url
        ann.city = s.city or ann.city
        ann.ownership = s.ownership or ann.ownership
        if not ann.levels:
            ann.levels = list(s.levels)
        else:
            for l in s.levels:
                if l not in ann.levels:
                    ann.levels.append(l)
    elif not ann.levels:
        ann.levels = infer_levels_from_text(ann.title, ann.school_name)
    return ann


_GUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_HR_DETAIL_URL_RE = re.compile(r"/(?:ptst|ssta)/JobVacancy/Detail\?ID=[0-9a-fA-F\-]{16,}", re.I)


def _extract_k12ea_detail_link(tr, page_url: str) -> Tuple[str, bool]:
    """
    從 hr.k12ea.gov.tw 職缺列精準抽出單筆詳情頁網址 (/ptst/JobVacancy/Detail?ID=<GUID>)，
    排除 href="#"、"javascript:" 與登入連結；若僅存在於按鈕／事件處理器的 GUID（含 AddFavorite），
    亦自動組裝成標準單筆詳情頁網址；回傳 (link, is_detail_page)。
    """
    # 1. 優先尋找指向 Detail 的有效 <a>
    for a in tr.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith("#") or href.lower().startswith("javascript:"):
            continue
        hl = href.lower()
        if "favorite" in hl or "login" in hl or "account" in hl:
            continue
        if "detail" in hl:
            return urljoin(page_url, href), True

    # 2. 次選：從 tr / a / button / td / input 的屬性抽出 Detail 路徑或非 favorite GUID
    fallback_guid = ""
    for el in [tr] + list(tr.find_all(["a", "button", "td", "input", "span", "i"])):
        for attr in ("onclick", "data-url", "data-href", "href", "data-id", "data-vacancy-id", "value", "id"):
            val = str(el.get(attr) or "").strip()
            if not val:
                continue
            m_path = _HR_DETAIL_URL_RE.search(val)
            if m_path:
                return urljoin("https://hr.k12ea.gov.tw/", m_path.group(0)), True
            m_guid = _GUID_RE.search(val)
            if m_guid:
                if "favorite" not in val.lower():
                    return f"https://hr.k12ea.gov.tw/ptst/JobVacancy/Detail?ID={m_guid.group(0)}", True
                if not fallback_guid:
                    fallback_guid = m_guid.group(0)

    # 3. 備援：掃描整列原始 HTML（許多按鈕如 AddFavorite('<GUID>') 傳入的正是該筆職缺的 Detail ID）
    row_html = str(tr)
    m_path = _HR_DETAIL_URL_RE.search(row_html)
    if m_path:
        return urljoin("https://hr.k12ea.gov.tw/", m_path.group(0)), True
    if not fallback_guid:
        m_guid = _GUID_RE.search(row_html)
        if m_guid:
            fallback_guid = m_guid.group(0)
    if fallback_guid:
        return f"https://hr.k12ea.gov.tw/ptst/JobVacancy/Detail?ID={fallback_guid}", True

    # 4. 退回列表頁（標記 is_detail_page=False，不偽造已爬內文，由 body_fetcher 略過列表頁）
    return page_url, False


def _find_k12ea_vacancy_table(soup: BeautifulSoup):
    """精準鎖定 hr.k12ea.gov.tw 的職缺列表 <table>，避免誤抓排版或頁首表格。"""
    tables = soup.find_all("table")
    for tbl in tables:
        hdr = tbl.get_text(" ", strip=True)[:200]
        if ("學校名稱" in hdr and ("領域" in hdr or "聘任期間" in hdr)) or ("甄試日期" in hdr and "職缺類型" in hdr):
            return tbl
    for tbl in tables:
        for tr in tbl.find_all("tr"):
            if len(tr.find_all("td")) >= 6:
                return tbl
    return None


async def fetch_k12ea_ptst(engine: PoliteHttpEngine, index: SchoolIndex, max_pages: int = 5) -> Tuple[List[Announcement], PortalStatus]:
    """教育部國教署：國中小代理代課教師人才庫媒合專區（多分頁 1~5 頁，涵蓋代理/代課/兼任/正式獨招；限台灣 IP）。"""
    base_url = "https://hr.k12ea.gov.tw/ptst/JobVacancy/Index"
    out: List[Announcement] = []
    seen = set()
    ok_any = False

    for page in range(1, max_pages + 1):
        url = base_url if page == 1 else f"https://hr.k12ea.gov.tw/ptst/JobVacancy?page={page}"
        res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK:
            if page == 1:
                note = "受教育部伺服器台灣地理 IP 或連線限制（在台本地網路執行即可直接抓取）" if res.status == CrawlStatus.GEO_OR_TIMEOUT else res.error
                return [], PortalStatus("國教署國中小代理代課平臺", "全國", base_url, res.status, 0, note)
            break
        ok_any = True
        soup = BeautifulSoup(res.text, "lxml")
        table = _find_k12ea_vacancy_table(soup)
        if not table:
            break
        added = 0
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) < 6:
                continue
            cols = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip() for td in tds]
            city, school_name, subject, pub_date, exam_date, period = cols[:6]
            if not school_name or school_name == "學校名稱":
                continue
            lvl_raw = cols[6] if len(cols) > 6 else ""
            jtype = cols[7] if len(cols) > 7 else ""
            link, is_detail_page = _extract_k12ea_detail_link(tr, url)
            key = f"{school_name}|{subject}|{pub_date}|{exam_date}|{jtype}|{link}"
            if key in seen:
                continue
            seen.add(key)
            title = f"{school_name} {jtype}教師甄選 - {subject}（聘期：{period}，甄試：{exam_date}）"
            clean_row_summary = "｜".join(
                p for p in [
                    f"地區：{city}" if city else "",
                    f"學校：{school_name}" if school_name else "",
                    f"領域(科目)：{subject}" if subject else "",
                    f"公告日期：{pub_date}" if pub_date else "",
                    f"甄試日期：{exam_date}" if exam_date else "",
                    f"聘任期間：{period}" if period else "",
                    f"教育級別：{lvl_raw}" if lvl_raw else "",
                    f"職缺類型：{jtype}" if jtype else "",
                ] if p
            )
            ann = Announcement(
                title=title,
                url=link,
                school_name=school_name,
                school_url="",
                city=city.replace("台", "臺"),
                levels=[lvl_raw] if lvl_raw in ("國小", "國中", "高中", "高職") else [],
                published_date=pub_date,
                source_type="portal",
                cms_detected="K12EA_PTST",
                snippet=clean_row_summary,
                # 僅在真正取得單筆 Detail 連結並由 body_fetcher 成功抓取詳情後才標記 body_fetched=True；
                # 若僅能退回列表頁，保持 body_text="" / body_fetched=False，不假冒「已爬內文」或灌水 A 級評分。
                body_text="",
                body_fetched=False,
                recruit_types=[jtype] if jtype else [],
            )
            out.append(_enrich_from_index(ann, index))
            added += 1
        if added == 0:
            break

    return out, PortalStatus(
        "國教署國中小代理代課平臺",
        "全國",
        base_url,
        CrawlStatus.OK if ok_any else CrawlStatus.GEO_OR_TIMEOUT,
        len(out),
        f"已抓 {max_pages} 頁" if ok_any else "",
    )


async def fetch_tsn_moe(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """
    教育部國教署：全國高級中等以下學校教師選聘網（新版官方網址 personnel.k12ea.gov.tw/tsn/）。
    註：舊網址 tsn.moe.edu.tw 已停用／移轉至 personnel.k12ea.gov.tw/tsn/。
    """
    candidates = (
        "https://personnel.k12ea.gov.tw/tsn/index/JobTShow.aspx?f=FUN201003161118253V1",
        "https://personnel.k12ea.gov.tw/tsn/",
    )
    res = None
    used_url = candidates[0]
    for u in candidates:
        used_url = u
        res = await engine.fetch(u, allow_url_healing=False, check_robots=False)
        if res.status == CrawlStatus.OK and len(res.text) > 500:
            break

    if not res or res.status != CrawlStatus.OK:
        st = res.status if res else CrawlStatus.GEO_OR_TIMEOUT
        note = "新版網址為 personnel.k12ea.gov.tw/tsn/（舊 tsn.moe.edu.tw 已停用；本機網路若無法直連可改直爬各校官網）"
        return [], PortalStatus("全國高級中等以下學校教師選聘網(新版)", "全國", candidates[1], st, 0, note)

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    # 1. 優先解析表格列（選聘網職缺表）
    for tr in soup.find_all("tr"):
        a = tr.find("a", href=True)
        if not a:
            continue
        title = clean_announcement_title(a.get_text(" ", strip=True))
        row_txt = re.sub(r"\s+", " ", tr.get_text(" ", strip=True))
        if not is_teacher_recruitment_text(f"{title} {row_txt[:80]}", strict_action=False):
            continue
        link = urljoin(used_url, a["href"])
        if link in seen:
            continue
        seen.add(link)
        m_date = DATE_IN_ROW_RE.search(row_txt)
        ann = Announcement(
            title=title if len(title) >= 10 else clean_announcement_title(row_txt[:100]),
            url=link,
            school_name="",
            school_url="",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="TSN_K12EA",
            snippet=row_txt[:180],
        )
        out.append(_enrich_from_index(ann, index))

    # 2. 備援解析一般超連結
    if not out:
        for a in soup.find_all("a", href=True):
            title = clean_announcement_title(a.get_text(" ", strip=True))
            if not is_teacher_recruitment_text(title, strict_action=False):
                continue
            link = urljoin(used_url, a["href"])
            if link in seen:
                continue
            seen.add(link)
            ann = Announcement(
                title=title,
                url=link,
                school_name="",
                school_url="",
                source_type="portal",
                cms_detected="TSN_K12EA",
            )
            out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("全國高級中等以下學校教師選聘網(新版)", "全國", used_url, CrawlStatus.OK, len(out))


async def fetch_tyc_tjob(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """桃園市代理代課教師甄選公告服務網（限台灣 IP，在台本機執行時自動抓取）。"""
    url = "https://t-job.nlps.tyc.edu.tw/"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        return [], PortalStatus("桃園市教師甄選公告服務網", "桃園市", url, res.status, 0, res.error)
    if "only in the ips of taiwan" in res.text.lower():
        return [], PortalStatus(
            "桃園市教師甄選公告服務網",
            "桃園市",
            url,
            CrawlStatus.GEO_OR_TIMEOUT,
            0,
            "僅限台灣 IP 瀏覽（在台本機執行即可自動抓取）",
        )

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    for tr in soup.find_all("tr"):
        a = tr.find("a", href=True)
        if not a:
            continue
        title = clean_announcement_title(a.get_text(" ", strip=True))
        if not is_teacher_recruitment_text(title, strict_action=False):
            continue
        full_url = urljoin(url, a["href"])
        if full_url in seen:
            continue
        seen.add(full_url)
        row_txt = tr.get_text(" ", strip=True)
        m_date = DATE_IN_ROW_RE.search(row_txt)
        ann = Announcement(
            title=title,
            url=full_url,
            school_name="",
            school_url="",
            city="桃園市",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="TYC_TJob",
        )
        out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("桃園市教師甄選公告服務網", "桃園市", url, CrawlStatus.OK, len(out))


async def fetch_tc_edu(engine: PoliteHttpEngine, index: SchoolIndex, max_pages: int = 6) -> Tuple[List[Announcement], PortalStatus]:
    """臺中市政府教育局：甄選介聘公告專區（多分頁 1~6 頁，含公私立高中、高職、國中、國小）。"""
    base_url = "https://www.tc.edu.tw/page/6ea0d0a0-c3e7-4485-9925-ac95271ad618?doc_term=%E7%94%84%E9%81%B8%E4%BB%8B%E8%81%98"
    out: List[Announcement] = []
    seen = set()
    ok_any = False

    for page in range(1, max_pages + 1):
        url = f"{base_url}&page={page}"
        res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK:
            if page == 1:
                return [], PortalStatus("臺中市政府教育局甄選介聘", "臺中市", base_url, res.status, 0, res.error)
            break
        ok_any = True
        soup = BeautifulSoup(res.text, "lxml")
        page_added = 0
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "news-content?id=" not in href:
                continue
            title = clean_announcement_title(a.get_text(" ", strip=True))
            if not is_teacher_recruitment_text(title, strict_action=True):
                continue
            full_url = urljoin(url, href)
            if full_url in seen:
                continue
            seen.add(full_url)
            parent_txt = a.parent.parent.get_text(" ", strip=True)[:160] if a.parent and a.parent.parent else ""
            m_date = DATE_IN_ROW_RE.search(parent_txt)
            ann = Announcement(
                title=title,
                url=full_url,
                school_name="",
                school_url="",
                city="臺中市",
                published_date=m_date.group(1) if m_date else "",
                source_type="portal",
                cms_detected="TC_EDU_Portal",
            )
            out.append(_enrich_from_index(ann, index))
            page_added += 1
        if page_added == 0 and page >= 2:
            break

    return out, PortalStatus(
        "臺中市政府教育局甄選介聘",
        "臺中市",
        base_url,
        CrawlStatus.OK if ok_any else CrawlStatus.NETWORK_ERROR,
        len(out),
        f"已抓 {max_pages} 頁",
    )


async def fetch_tn_104(engine: PoliteHttpEngine, index: SchoolIndex, max_pages: int = 6) -> Tuple[List[Announcement], PortalStatus]:
    """臺南市代課人力銀行 (104.tn.edu.tw/Jlist.aspx) — ASP.NET PostBack 多分頁抓取全部待聘缺額。"""
    url = "https://104.tn.edu.tw/Jlist.aspx"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        return [], PortalStatus("臺南市代課人力銀行", "臺南市", url, res.status, 0, res.error)

    out: List[Announcement] = []
    seen = set()

    def _parse_page(html: str) -> Tuple[BeautifulSoup, int]:
        soup = BeautifulSoup(html, "lxml")
        added = 0
        for tr in soup.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) < 6:
                continue
            cells = [td.get_text(" ", strip=True) for td in tds]
            # 格式: ['選取', '職缺科目', '身障', '學校名稱', '公告日期', '狀態']
            if cells[0] != "選取" or len(cells[3]) < 2:
                continue
            subj, school_name, pub_date, status_txt = cells[1], cells[3], cells[4], cells[5]
            if "待聘" not in status_txt and "甄選" not in status_txt:
                continue
            key = f"{school_name}|{subj}|{pub_date[:10]}"
            if key in seen:
                continue
            seen.add(key)
            title = f"臺南市{school_name} 誠徵 {subj} 代理/代課教師（{status_txt}）"
            ann = Announcement(
                title=title,
                url=url,
                school_name=school_name,
                school_url="",
                city="臺南市",
                published_date=pub_date[:10],
                source_type="portal",
                cms_detected="TN_104_Portal",
                snippet=f"職缺科目:{subj} 狀態:{status_txt} 公告日:{pub_date}",
                recruit_types=["代課", "代理"],
            )
            out.append(_enrich_from_index(ann, index))
            added += 1
        return soup, added

    soup, _ = _parse_page(res.text)
    pages_fetched = 1

    import time as _time
    t_start = _time.monotonic()
    # 依序透過 ASP.NET __doPostBack 翻頁抓取第 2 ~ max_pages 頁（內建 13s 時間預算確保已抓頁面絕不遺失）
    for page_num in range(2, max_pages + 1):
        if _time.monotonic() - t_start > 13.0:
            break
        pb_link = soup.find("a", href=re.compile(rf"Page\${page_num}['\"]"))
        if not pb_link:
            break
        m = re.search(r"__doPostBack\(['\"]([^'\"]+)['\"],\s*['\"]([^'\"]+)['\"]\)", pb_link["href"])
        if not m:
            break
        form_data = {
            inp["name"]: inp.get("value", "")
            for inp in soup.find_all("input", {"name": True})
            if inp.get("type") in ("hidden", None, "text")
        }
        form_data["__EVENTTARGET"] = m.group(1)
        form_data["__EVENTARGUMENT"] = m.group(2)
        res_next = await engine.fetch(url, method="POST", data=form_data, allow_url_healing=False, check_robots=False)
        if res_next.status != CrawlStatus.OK or not res_next.text:
            break
        soup, added = _parse_page(res_next.text)
        pages_fetched += 1
        if added == 0 and page_num >= 3:
            break

    return out, PortalStatus(
        "臺南市代課人力銀行",
        "臺南市",
        url,
        CrawlStatus.OK,
        len(out),
        f"已抓 {pages_fetched} 頁待聘職缺",
    )


async def fetch_hc_edu_job(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """新竹市教育網：教師甄選公告（國小代課 pS、國小正式 pF、中學代課 jS、中學正式 jF；精準擷取學校與科目欄）。"""
    base = "https://www.hc.edu.tw/job/"
    out: List[Announcement] = []
    seen = set()
    ok_any = False

    tabs = (
        ("pS", "國小", []),
        ("pF", "國小", ["獨招"]),
        ("jS", "國中", []),
        ("jF", "國中", ["獨招"]),
    )
    for classify, lvl, default_types in tabs:
        url = f"{base}Default.aspx?classify={classify}"
        res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK:
            continue
        ok_any = True
        soup = BeautifulSoup(res.text, "lxml")
        for tr in soup.find_all("tr"):
            a = tr.find("a", href=re.compile(r"detail\.aspx", re.I))
            if not a:
                continue
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            # 標準表格欄位：['序號', '公告日期', '學校', '科目', '公告標題']
            pub_date = ""
            col_school = ""
            col_subject = ""
            if len(tds) >= 5:
                pub_date = tds[1]
                col_school = tds[2]
                col_subject = tds[3]
            else:
                m_date = DATE_IN_ROW_RE.search(" ".join(tds))
                pub_date = m_date.group(1) if m_date else ""

            title = clean_announcement_title(a.get_text(" ", strip=True))
            if not is_teacher_recruitment_text(f"{title} {col_subject}", strict_action=False):
                continue

            full_url = urljoin(base, a["href"])
            if full_url in seen:
                continue
            seen.add(full_url)

            # 僅在標題完全未提校名時才補上學校欄名稱（避免「華德福實校國小 新竹市華德福實驗學校」重複）
            stem = re.sub(r"(?:國民小學|國民中學|實驗學校|國小|國中|高中|高職|實中|附小|實校)$", "", col_school).strip()
            if col_school and (not stem or stem[:2] not in title) and not re.search(r"國民小學|國民中學|實驗學校|國小|國中|高中|高職|實中|附小", title):
                display_title = f"{col_school} {title}"
            else:
                display_title = title

            ann = Announcement(
                title=display_title,
                url=full_url,
                school_name=col_school,
                school_url="",
                city="新竹市",
                levels=[lvl],
                published_date=pub_date[:10],
                source_type="portal",
                cms_detected="HC_EDU_Job",
                snippet=f"招考科目：{col_subject}" if col_subject else "",
                recruit_types=list(default_types),
            )
            out.append(_enrich_from_index(ann, index))

    return out, PortalStatus(
        "新竹市教育網教師甄選公告",
        "新竹市",
        base,
        CrawlStatus.OK if ok_any else CrawlStatus.NETWORK_ERROR,
        len(out),
        "含國小/中學 代理代課＋正式",
    )


async def fetch_chc_boe(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """彰化縣甄選介聘天地（國小自辦 boe_bb11 + 國中自辦 boe_bb12，自動解開 javascript:view_Win(id)）。"""
    base = "https://volunteer.chc.edu.tw/boe/"
    out: List[Announcement] = []
    seen = set()
    ok_any = False
    for page, lvl in (("boe_bb11.php", "國小"), ("boe_bb12.php", "國中")):
        url = base + page
        res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK:
            continue
        ok_any = True
        soup = BeautifulSoup(res.text, "lxml")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            m_id = re.search(r"view_Win\((\d+)\)", href)
            if not m_id:
                continue
            title = clean_announcement_title(a.get_text(" ", strip=True))
            if not is_teacher_recruitment_text(title, strict_action=False):
                continue
            full_url = f"{base}view.php?view={m_id.group(1)}"
            if full_url in seen:
                continue
            seen.add(full_url)
            tr = a.find_parent("tr")
            m_date = DATE_IN_ROW_RE.search(tr.get_text(" ", strip=True)) if tr else None
            ann = Announcement(
                title=title,
                url=full_url,
                school_name="",
                school_url="",
                city="彰化縣",
                levels=[lvl],
                published_date=m_date.group(1) if m_date else "",
                source_type="portal",
                cms_detected="CHC_BOE_Portal",
            )
            out.append(_enrich_from_index(ann, index))
    return out, PortalStatus(
        "彰化縣甄選介聘天地",
        "彰化縣",
        base,
        CrawlStatus.OK if ok_any else CrawlStatus.NETWORK_ERROR,
        len(out),
    )


async def fetch_ptc_edu(engine: PoliteHttpEngine, index: SchoolIndex, max_pages: int = 5) -> Tuple[List[Announcement], PortalStatus]:
    """屏東縣政府各級學校公告系統（Ajax 多分頁抓取全縣學校教師甄選公告）。"""
    portal_url = "https://portal.ptc.edu.tw/bulletin/public.php?S=1"
    out: List[Announcement] = []
    seen = set()
    ok_any = False

    for page in range(max_pages):
        ajax_url = f"https://portal.ptc.edu.tw/bulletin/ajax_public.php?school=1&sort=0&position=2&page={page}"
        res = await engine.fetch(ajax_url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK or len(res.text) < 200:
            if page == 0:
                return [], PortalStatus("屏東縣政府各級學校公告", "屏東縣", portal_url, res.status, 0, res.error)
            break
        ok_any = True
        soup = BeautifulSoup(res.text, "lxml")
        trs = soup.find_all("tr")
        if len(trs) <= 1:
            break
        for tr in trs[1:]:
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(tds) < 4:
                continue
            sn, pub_date, raw_title, col_school = tds[0], tds[1], tds[2], tds[3]
            title = clean_announcement_title(raw_title)
            if not is_teacher_recruitment_text(title, strict_action=True):
                continue
            full_url = f"https://portal.ptc.edu.tw/bulletin/view.php?sn={sn}" if sn else portal_url
            if full_url in seen:
                continue
            seen.add(full_url)
            ann = Announcement(
                title=title,
                url=full_url,
                school_name=col_school,
                school_url="",
                city="屏東縣",
                published_date=pub_date,
                source_type="portal",
                cms_detected="PTC_EDU_Bulletin",
            )
            out.append(_enrich_from_index(ann, index))

    return out, PortalStatus(
        "屏東縣政府各級學校公告",
        "屏東縣",
        portal_url,
        CrawlStatus.OK if ok_any else CrawlStatus.NETWORK_ERROR,
        len(out),
        f"已抓 {max_pages} 頁",
    )


async def fetch_hlc_news(engine: PoliteHttpEngine, index: SchoolIndex, max_pages: int = 5) -> Tuple[List[Announcement], PortalStatus]:
    """花蓮縣政府教育處：學校公告（多分頁 1~5 頁）。"""
    base_url = "https://news.hlc.edu.tw/modules/news/index.php?page=school"
    out: List[Announcement] = []
    seen = set()
    ok_any = False

    for page in range(1, max_pages + 1):
        url = f"{base_url}&g2p={page}"
        res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK:
            if page == 1:
                return [], PortalStatus("花蓮縣教育處學校公告", "花蓮縣", base_url, res.status, 0, res.error)
            break
        ok_any = True
        soup = BeautifulSoup(res.text, "lxml")
        for a in soup.find_all("a", href=True):
            if "id=" not in a["href"]:
                continue
            title = clean_announcement_title(a.get_text(" ", strip=True))
            if not is_teacher_recruitment_text(title, strict_action=True):
                continue
            full_url = urljoin(url, a["href"])
            if full_url in seen:
                continue
            seen.add(full_url)
            tr = a.find_parent("tr")
            m_date = DATE_IN_ROW_RE.search(tr.get_text(" ", strip=True)) if tr else None
            ann = Announcement(
                title=title,
                url=full_url,
                school_name="",
                school_url="",
                city="花蓮縣",
                published_date=m_date.group(1) if m_date else "",
                source_type="portal",
                cms_detected="HLC_EDU_News",
            )
            out.append(_enrich_from_index(ann, index))

    return out, PortalStatus(
        "花蓮縣教育處學校公告",
        "花蓮縣",
        base_url,
        CrawlStatus.OK if ok_any else CrawlStatus.NETWORK_ERROR,
        len(out),
        f"已抓 {max_pages} 頁",
    )


async def fetch_cyc_edu(engine: PoliteHttpEngine, index: SchoolIndex, max_pages: int = 5) -> Tuple[List[Announcement], PortalStatus]:
    """嘉義縣教育資訊網「人事選聘」專區 (TadNews ncsn=4，多分頁 1~5 頁)。"""
    base_url = "https://www.cyc.edu.tw/modules/tadnews/index.php?ncsn=4"
    out: List[Announcement] = []
    seen = set()
    ok_any = False

    for page in range(1, max_pages + 1):
        url = f"{base_url}&g2p={page}"
        res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK:
            if page == 1:
                return [], PortalStatus("嘉義縣教育資訊網(人事選聘)", "嘉義縣", base_url, res.status, 0, res.error)
            break
        ok_any = True
        soup = BeautifulSoup(res.text, "lxml")
        for a in soup.find_all("a", href=True):
            if "nsn=" not in a["href"]:
                continue
            title = clean_announcement_title(a.get_text(" ", strip=True))
            if not is_teacher_recruitment_text(title, strict_action=True):
                continue
            full_url = urljoin(url, a["href"])
            if full_url in seen:
                continue
            seen.add(full_url)
            tr = a.find_parent("tr")
            m_date = DATE_IN_ROW_RE.search(tr.get_text(" ", strip=True)) if tr else None
            ann = Announcement(
                title=title,
                url=full_url,
                school_name="",
                school_url="",
                city="嘉義縣",
                published_date=m_date.group(1) if m_date else "",
                source_type="portal",
                cms_detected="CYC_TadNews",
            )
            out.append(_enrich_from_index(ann, index))

    return out, PortalStatus(
        "嘉義縣教育資訊網(人事選聘)",
        "嘉義縣",
        base_url,
        CrawlStatus.OK if ok_any else CrawlStatus.NETWORK_ERROR,
        len(out),
        f"已抓 {max_pages} 頁",
    )


async def fetch_ylc_edu(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """雲林縣教育網：本縣教師甄選介聘專區。"""
    url = "https://education.ylc.edu.tw/News.aspx?n=101459&sms=54450"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        return [], PortalStatus("雲林縣教育網教師甄選專區", "雲林縣", url, res.status, 0, res.error)

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        if "News_Content.aspx" not in a["href"]:
            continue
        title = clean_announcement_title(a.get_text(" ", strip=True))
        if not is_teacher_recruitment_text(title, strict_action=True):
            continue
        full_url = urljoin(url, a["href"])
        if full_url in seen:
            continue
        seen.add(full_url)
        tr = a.find_parent("tr")
        m_date = DATE_IN_ROW_RE.search(tr.get_text(" ", strip=True)) if tr else None
        ann = Announcement(
            title=title,
            url=full_url,
            school_name="",
            school_url="",
            city="雲林縣",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="YLC_EDU_Portal",
        )
        out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("雲林縣教育網教師甄選專區", "雲林縣", url, CrawlStatus.OK, len(out))


async def fetch_ntue_job(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """國立臺北教育大學師資培育處：雙北與全國中小學教師職缺轉知彙整。"""
    url = "https://ote.ntue.edu.tw/p/412-1008-4643.php?Lang=zh-tw"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        return [], PortalStatus("國北教大師培處教師職缺", "全國", url, res.status, 0, res.error)

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        title = clean_announcement_title(a.get_text(" ", strip=True))
        if not is_teacher_recruitment_text(title, strict_action=True):
            continue
        full_url = urljoin(url, a["href"])
        if full_url in seen:
            continue
        seen.add(full_url)
        parent_txt = a.parent.get_text(" ", strip=True)[:120] if a.parent else ""
        m_date = DATE_IN_ROW_RE.search(parent_txt)
        ann = Announcement(
            title=title,
            url=full_url,
            school_name="",
            school_url="",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="NTUE_Job_Portal",
        )
        out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("國北教大師培處教師職缺", "全國", url, CrawlStatus.OK, len(out))


async def fetch_ntpc_esa(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """
    新北市政府教育局電子公告區（開放 JSON API，含 6 碼教育部學校代碼、精準 ISO 日期與完整 HTML 內文）。
    覆蓋新北市 343 所公私立高國中小「甄(遴)選」(opn_lib=22) 與教職公告。
    """
    import json as _json

    api_url = "https://esa.ntpc.edu.tw/web-elec-bulletin/open/oauth_data/op_api/temopn_edu_list"
    page_base = "https://esa.ntpc.edu.tw/module/elec-bulletin/module/elec-bulletin/ap/newsp"
    res = await engine.fetch(api_url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK or not res.text.strip().startswith("["):
        return [], PortalStatus("新北市教育局電子公告區", "新北市", page_base, res.status, 0, res.error)

    try:
        rows = _json.loads(res.text)
    except Exception as exc:
        return [], PortalStatus("新北市教育局電子公告區", "新北市", page_base, CrawlStatus.HTTP_ERROR, 0, str(exc))

    out: List[Announcement] = []
    seen = set()
    for item in rows:
        if not isinstance(item, dict):
            continue
        title = clean_announcement_title(str(item.get("opn_title") or item.get("opn_title_trim") or ""))
        if not title:
            continue
        opn_lib = str(item.get("opn_lib") or "")
        strict = opn_lib != "22"
        if not is_teacher_recruitment_text(title, strict_action=strict):
            continue
        uuid_str = str(item.get("uuid") or "").strip()
        # 新北市 SPA 詳情路由（同時提供校網網址供使用者直達）
        detail_url = (
            f"https://esa.ntpc.edu.tw/module/elec-bulletin/module/elec-bulletin/ap/news-contentp?uuid={uuid_str}"
            if uuid_str
            else page_base
        )
        key = uuid_str or title[:50]
        if key in seen:
            continue
        seen.add(key)

        pub_raw = str(item.get("opn_sdate_display") or item.get("opn_sdate") or "").strip()[:10]
        if len(pub_raw) == 8 and pub_raw.isdigit():
            pub_raw = f"{pub_raw[:4]}-{pub_raw[4:6]}-{pub_raw[6:8]}"

        # 內文直接從官方 JSON 的 opn_content 解析，無須額外發 HTTP 請求即達 100% 內文覆蓋
        raw_html = str(item.get("opn_content") or item.get("opn_content_trim") or "")
        body_clean = ""
        if raw_html:
            body_clean = re.sub(r"\s+", " ", BeautifulSoup(raw_html, "lxml").get_text(" ", strip=True)).strip()[:4000]

        schno = str(item.get("con_schno") or "").strip()
        sch = index.by_code.get(schno) if schno else None
        sch_name = sch.name if sch else ""
        sch_url = sch.url if sch else ""
        levels = list(sch.levels) if sch else []
        ownership = sch.ownership if sch else ""

        if not levels:
            st_disp = str(item.get("opn_schtype_display") or "")
            for lv in ("國小", "國中", "高中", "高職"):
                if lv in st_disp and lv not in levels:
                    levels.append(lv)
            if "高中職" in st_disp and not any(x in levels for x in ("高中", "高職")):
                levels.append("高中")

        ann = Announcement(
            title=title,
            url=detail_url,
            school_name=sch_name,
            school_url=sch_url,
            city="新北市",
            levels=levels,
            ownership=ownership,
            published_date=pub_raw,
            source_type="portal",
            cms_detected="NTPC_ESA_JSON",
            snippet=(body_clean[:240] if body_clean else title[:180]),
            body_text=body_clean,
            body_fetched=bool(body_clean),
        )
        out.append(_enrich_from_index(ann, index))

    return out, PortalStatus(
        "新北市教育局電子公告區",
        "新北市",
        page_base,
        CrawlStatus.OK,
        len(out),
        f"JSON 開放資料共掃描 {len(rows)} 則，精準命中 {len(out)} 則教職甄選",
    )


async def fetch_ntct_sso(engine: PoliteHttpEngine, index: SchoolIndex, max_pages: int = 8) -> Tuple[List[Announcement], PortalStatus]:
    """南投縣政府教育處：校園徵才公告板（sso.ntct.edu.tw/Bulletin/boardone.aspx?CLASSID=4，多分頁 1~8 頁）。"""
    base_url = "https://sso.ntct.edu.tw/Bulletin/boardone.aspx?CLASSID=4"
    out: List[Announcement] = []
    seen = set()
    ok_any = False

    for page in range(1, max_pages + 1):
        url = base_url if page == 1 else f"{base_url}&Page={page}"
        res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK:
            if page == 1:
                return [], PortalStatus("南投縣教育處校園徵才", "南投縣", base_url, res.status, 0, res.error)
            break
        ok_any = True
        soup = BeautifulSoup(res.text, "lxml")
        page_added = 0
        for tr in soup.find_all("tr"):
            a = tr.find("a", href=re.compile(r"Detail\.aspx", re.I))
            if not a:
                continue
            title = clean_announcement_title(a.get_text(" ", strip=True))
            if not is_teacher_recruitment_text(title, strict_action=True):
                continue
            full_url = urljoin(url, a["href"])
            if full_url in seen:
                continue
            seen.add(full_url)
            row_txt = tr.get_text(" ", strip=True)
            m_date = DATE_IN_ROW_RE.search(row_txt)
            ann = Announcement(
                title=title,
                url=full_url,
                school_name="",
                school_url="",
                city="南投縣",
                published_date=m_date.group(1) if m_date else "",
                source_type="portal",
                cms_detected="NTCT_SSO_Portal",
            )
            out.append(_enrich_from_index(ann, index))
            page_added += 1
        if page_added == 0 and page >= 2:
            break

    return out, PortalStatus(
        "南投縣教育處校園徵才",
        "南投縣",
        base_url,
        CrawlStatus.OK if ok_any else CrawlStatus.NETWORK_ERROR,
        len(out),
        f"已抓 {max_pages} 頁",
    )


async def fetch_ilc_main(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """宜蘭縣政府教育處公告系統（ilcmain.ilc.edu.tw）：抓取介聘甄選分類與代理／代課關鍵字搜尋結果。"""
    base_url = "https://ilcmain.ilc.edu.tw/"
    res0 = await engine.fetch(base_url, allow_url_healing=False, check_robots=False)
    if res0.status != CrawlStatus.OK:
        return [], PortalStatus("宜蘭縣教育處公告系統", "宜蘭縣", base_url, res0.status, 0, res0.error)

    out: List[Announcement] = []
    seen = set()

    def _parse_grid(html: str) -> None:
        s = BeautifulSoup(html, "lxml")
        for tr in s.select("#MainContent_GridView1 tr, table tr"):
            tds = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip() for td in tr.find_all("td")]
            if len(tds) < 5:
                continue
            row_txt = " ".join(tds)
            # 常見欄位：[發布日, 截止日, 公告編號, 發布單位(校名), 分類, 主旨...]
            m_num = re.search(r"\b(\d{5,7})\b", " ".join(tds[:4]))
            num = m_num.group(1) if m_num else ""
            m_subj = re.search(r"主旨[:：]\s*(.+?)(?:\s*附檔[:：]|$)", row_txt)
            raw_title = m_subj.group(1).strip() if m_subj else tds[-1]
            title = clean_announcement_title(raw_title)
            if not title or not is_teacher_recruitment_text(title, strict_action=True):
                continue
            detail_url = f"https://ilcmain.ilc.edu.tw/Search?num={num}" if num else base_url
            key = num or title[:45]
            if key in seen:
                continue
            seen.add(key)
            m_date = DATE_IN_ROW_RE.search(tds[0] if tds else row_txt)
            unit = tds[3] if len(tds) > 3 else ""
            ann = Announcement(
                title=title,
                url=detail_url,
                school_name=unit if any(k in unit for k in ("國小", "國中", "高中", "高職", "實中", "附小")) else "",
                school_url="",
                city="宜蘭縣",
                published_date=m_date.group(1) if m_date else "",
                source_type="portal",
                cms_detected="ILC_Edu_Portal",
                snippet=f"發布單位:{unit} 公告編號:{num}" if num else "",
            )
            out.append(_enrich_from_index(ann, index))

    _parse_grid(res0.text)
    s0 = BeautifulSoup(res0.text, "lxml")
    base_form = {
        inp["name"]: inp.get("value", "")
        for inp in s0.find_all("input", {"name": True})
        if inp.get("type") not in ("submit", "button", "image")
    }

    # 1. 點選「介聘甄選」頁籤（LinkButton9）
    fd_cat = dict(base_form)
    fd_cat["__EVENTTARGET"] = "ctl00$MainContent$LinkButton9"
    fd_cat["__EVENTARGUMENT"] = ""
    r_cat = await engine.fetch(base_url, method="POST", data=fd_cat, allow_url_healing=False, check_robots=False)
    if r_cat.status == CrawlStatus.OK and r_cat.text:
        _parse_grid(r_cat.text)

    # 2. 依序搜尋「代理教師」「代課教師」「兼任教師」補齊近月公告
    for kw in ("代理教師", "代課教師", "教師甄選"):
        fd_kw = dict(base_form)
        fd_kw["ctl00$MainContent$TbxSearch"] = kw
        fd_kw["ctl00$MainContent$BtnSearch"] = "搜尋"
        r_kw = await engine.fetch(base_url, method="POST", data=fd_kw, allow_url_healing=False, check_robots=False)
        if r_kw.status == CrawlStatus.OK and r_kw.text:
            _parse_grid(r_kw.text)

    return out, PortalStatus("宜蘭縣教育處公告系統", "宜蘭縣", base_url, CrawlStatus.OK, len(out))


async def fetch_matsu_edu(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """連江縣政府教育處：教師甄選介聘專區（www.matsu.edu.tw/Publish.aspx?cnid=38）。"""
    url = "https://www.matsu.edu.tw/Publish.aspx?cnid=38"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        return [], PortalStatus("連江縣教育處教師甄選介聘", "連江縣", url, res.status, 0, res.error)

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "cnid=38" not in href or "p=" not in href:
            continue
        title = clean_announcement_title(a.get_text(" ", strip=True))
        if not is_teacher_recruitment_text(title, strict_action=True):
            continue
        full_url = urljoin(url, href)
        if full_url in seen:
            continue
        seen.add(full_url)
        parent = a.find_parent(["tr", "li", "div"])
        ptxt = parent.get_text(" ", strip=True) if parent else ""
        m_date = DATE_IN_ROW_RE.search(ptxt)
        ann = Announcement(
            title=title,
            url=full_url,
            school_name="",
            school_url="",
            city="連江縣",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="Matsu_Edu_Portal",
        )
        out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("連江縣教育處教師甄選介聘", "連江縣", url, CrawlStatus.OK, len(out))


async def fetch_kh_employ(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """高雄市政府教育局甄選公告網（employ.kh.edu.tw，涵蓋全市代理代課招考；限台灣 IP）。"""
    url = "https://employ.kh.edu.tw/"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        note = "受高雄市教育局伺服器台灣地理 IP 限制（在台本機執行即可直接抓取）" if res.status == CrawlStatus.GEO_OR_TIMEOUT else res.error
        return [], PortalStatus("高雄市教育局甄選公告", "高雄市", url, res.status, 0, note)

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    for tr in soup.find_all("tr"):
        a = tr.find("a", href=True)
        if not a:
            continue
        row_txt = re.sub(r"\s+", " ", tr.get_text(" ", strip=True))
        title = clean_announcement_title(a.get_text(" ", strip=True))
        if len(title) < 8:
            title = clean_announcement_title(row_txt[:110])
        if not is_teacher_recruitment_text(f"{title} {row_txt[:80]}", strict_action=False):
            continue
        full_url = urljoin(url, a["href"])
        if full_url in seen:
            continue
        seen.add(full_url)
        m_date = DATE_IN_ROW_RE.search(row_txt)
        ann = Announcement(
            title=title,
            url=full_url,
            school_name="",
            school_url="",
            city="高雄市",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="KH_Employ_Portal",
            snippet=row_txt[:180],
        )
        out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("高雄市教育局甄選公告", "高雄市", url, CrawlStatus.OK, len(out))


async def fetch_ttct_exam(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """臺東縣政府教育處：各校甄選公告系統（portal.boe.ttct.edu.tw/bulletin/public_exam.php；限台灣 IP）。"""
    url = "https://portal.boe.ttct.edu.tw/bulletin/public_exam.php"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        note = "受臺東縣教育處伺服器台灣地理 IP 限制（在台本機執行即可直接抓取）" if res.status == CrawlStatus.GEO_OR_TIMEOUT else res.error
        return [], PortalStatus("臺東縣教育處各校甄選", "臺東縣", url, res.status, 0, note)

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    for tr in soup.find_all("tr"):
        a = tr.find("a", href=True)
        if not a:
            continue
        title = clean_announcement_title(a.get_text(" ", strip=True))
        if not is_teacher_recruitment_text(title, strict_action=True):
            continue
        full_url = urljoin(url, a["href"])
        if full_url in seen:
            continue
        seen.add(full_url)
        row_txt = tr.get_text(" ", strip=True)
        m_date = DATE_IN_ROW_RE.search(row_txt)
        ann = Announcement(
            title=title,
            url=full_url,
            school_name="",
            school_url="",
            city="臺東縣",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="TTCT_Exam_Portal",
        )
        out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("臺東縣教育處各校甄選", "臺東縣", url, CrawlStatus.OK, len(out))


async def fetch_cy_edu(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """嘉義市政府教育處：教師甄選專區（edu.chiayi.gov.tw；限台灣 IP）。"""
    url = "https://edu.chiayi.gov.tw/News.aspx?n=4526&sms=12194&_CSN=0"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        note = "受嘉義市教育處伺服器台灣地理 IP 限制（在台本機執行即可直接抓取）" if res.status == CrawlStatus.GEO_OR_TIMEOUT else res.error
        return [], PortalStatus("嘉義市教育處教師甄選", "嘉義市", url, res.status, 0, note)

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        if "News_Content.aspx" not in a["href"]:
            continue
        title = clean_announcement_title(a.get_text(" ", strip=True))
        if not is_teacher_recruitment_text(title, strict_action=True):
            continue
        full_url = urljoin(url, a["href"])
        if full_url in seen:
            continue
        seen.add(full_url)
        tr = a.find_parent("tr")
        m_date = DATE_IN_ROW_RE.search(tr.get_text(" ", strip=True)) if tr else None
        ann = Announcement(
            title=title,
            url=full_url,
            school_name="",
            school_url="",
            city="嘉義市",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="CY_Edu_Portal",
        )
        out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("嘉義市教育處教師甄選", "嘉義市", url, CrawlStatus.OK, len(out))


async def fetch_mlc_edu(engine: PoliteHttpEngine, index: SchoolIndex) -> Tuple[List[Announcement], PortalStatus]:
    """苗栗縣政府教育處：教師甄選公告（www.mlc.edu.tw；限台灣 IP）。"""
    url = "https://www.mlc.edu.tw/System/main/News/Index.php?MainCateID=10"
    res = await engine.fetch(url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK:
        note = "受苗栗縣教育處伺服器台灣地理 IP 限制（在台本機執行即可直接抓取）" if res.status == CrawlStatus.GEO_OR_TIMEOUT else res.error
        return [], PortalStatus("苗栗縣教育處教師甄選", "苗栗縣", url, res.status, 0, note)

    soup = BeautifulSoup(res.text, "lxml")
    out: List[Announcement] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        title = clean_announcement_title(a.get_text(" ", strip=True))
        if not is_teacher_recruitment_text(title, strict_action=True):
            continue
        full_url = urljoin(url, a["href"])
        if full_url in seen:
            continue
        seen.add(full_url)
        tr = a.find_parent(["tr", "li"])
        m_date = DATE_IN_ROW_RE.search(tr.get_text(" ", strip=True)) if tr else None
        ann = Announcement(
            title=title,
            url=full_url,
            school_name="",
            school_url="",
            city="苗栗縣",
            published_date=m_date.group(1) if m_date else "",
            source_type="portal",
            cms_detected="MLC_Edu_Portal",
        )
        out.append(_enrich_from_index(ann, index))
    return out, PortalStatus("苗栗縣教育處教師甄選", "苗栗縣", url, CrawlStatus.OK, len(out))


async def fetch_all_portals(
    engine: PoliteHttpEngine,
    schools: List[School],
    target_cities: Optional[List[str]] = None,
) -> Tuple[List[Announcement], List[PortalStatus]]:
    """並行查詢全國及相關縣市官方教師甄選平台（共 20 大官方與師培彙整平臺）。"""
    index = SchoolIndex(schools)
    city_norms = [c.replace("台", "臺") for c in (target_cities or [])]

    tasks = [
        ("全國", fetch_k12ea_ptst),
        ("全國", fetch_tsn_moe),
        ("全國", fetch_ntue_job),
        ("新北市", fetch_ntpc_esa),
        ("桃園市", fetch_tyc_tjob),
        ("新竹市", fetch_hc_edu_job),
        ("苗栗縣", fetch_mlc_edu),
        ("臺中市", fetch_tc_edu),
        ("彰化縣", fetch_chc_boe),
        ("南投縣", fetch_ntct_sso),
        ("雲林縣", fetch_ylc_edu),
        ("嘉義市", fetch_cy_edu),
        ("嘉義縣", fetch_cyc_edu),
        ("臺南市", fetch_tn_104),
        ("高雄市", fetch_kh_employ),
        ("屏東縣", fetch_ptc_edu),
        ("宜蘭縣", fetch_ilc_main),
        ("花蓮縣", fetch_hlc_news),
        ("臺東縣", fetch_ttct_exam),
        ("連江縣", fetch_matsu_edu),
    ]

    async def _guarded(p_city: str, fn):
        try:
            return await asyncio.wait_for(fn(engine, index), timeout=35.0)
        except asyncio.TimeoutError:
            return [], PortalStatus(fn.__name__, p_city, "", CrawlStatus.GEO_OR_TIMEOUT, 0, "單一平台逾時已自動跳過")

    selected = []
    for p_city, fn in tasks:
        if not city_norms or p_city == "全國" or any(c in p_city for c in city_norms):
            selected.append(_guarded(p_city, fn))

    results = await asyncio.gather(*selected, return_exceptions=True)
    all_anns: List[Announcement] = []
    statuses: List[PortalStatus] = []
    for item in results:
        if isinstance(item, Exception):
            continue
        anns, st = item
        all_anns.extend(anns)
        statuses.append(st)
    return all_anns, statuses
