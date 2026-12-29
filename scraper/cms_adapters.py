"""
台灣各級學校網站多 CMS 公告擷取轉接器（Tier 1 結構化 API + Tier 2 通用啟發式 + Tier 3 SPA 渲染）。

支援實測涵蓋全台絕大多數校網的 7 大系統：
1. 數位果子 iSchool 校園雲端網  -> 直接呼叫 POST /ischool/widget/site_news/news_query_json.php
2. 威朋 RPage 校網              -> 擷取首頁 + /p/403-* 公告分類頁與 /p/406-* 詳情連結
3. XOOPS / TadNews 校網         -> 擷取首頁 + /modules/tadnews/index.php 或 rss.php
4. WordPress 校網               -> 優先查詢 /wp-json/wp/v2/posts REST API
5. 臺中市校務公告網              -> 直接存取 school.tc.edu.tw/open-message/{code}
6. 傳統 HTML / ASP / PHP / iframe 校網 -> 自動追蹤公告 iframe、1-hop 公告/人事/徵才頁、RSS、javascript:view_Win()
7. 全誼 NSS / Vue SPA 校網       -> 可選用 Playwright 無頭瀏覽器渲染 DOM（僅對非阻擋站點啟用）
"""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import re
import warnings
from typing import List, Set, Tuple
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)
try:
    from bs4 import XMLParsedAsHTMLWarning

    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
except ImportError:
    pass

from .classifier import canonical_title_key, clean_announcement_title, is_teacher_recruitment_text
from .http_engine import PoliteHttpEngine
from .models import Announcement, CrawlStatus, School, SiteCrawlReport

# 站內一跳（1-hop）公告/徵才/人事分頁偵測關鍵字
PRIORITY_RECRUIT_PAGE_RE = re.compile(
    r"(?:教師甄選|甄選公告|甄選專區|甄選資訊|教甄|教師徵才|代理教師|代課教師|徵才公告|徵才專區|人事室|人事公告)"
)
NOTICE_PAGE_TEXT_RE = re.compile(
    r"(?:最新消息|校園公告|校務公告|行政公告|處室公告|人事公告|人事室|教師甄選|甄選公告|甄選資訊|徵才|代理|代課|更多公告|更多消息|全部公告|榮譽與公告)"
)
NOTICE_PAGE_HREF_RE = re.compile(
    r"(?:news|ann|bulletin|tadnews|p/403-|open-message|latestevent|job|recruit|hr|personnel)",
    re.I,
)
SKIP_HREF_RE = re.compile(
    r"^(?:mailto:|tel:|#|javascript:\s*(?:void|;|$))",
    re.I,
)
DATE_RE = re.compile(r"((?:20\d{2}|1[01]\d)[/\-\.]\d{1,2}[/\-\.]\d{1,2})")


def detect_cms_type(url: str, html: str) -> str:
    h = html.lower()
    u = url.lower()
    if "ischool/widget/" in h or "ischool/publish_page" in h or "數位果子ischool" in h:
        return "iSchool"
    if re.search(r"/p/40[3456]-\d+-", h) or "/var/file/" in h:
        return "RPage"
    if "modules/tadnews" in h or "modules/tad_" in h:
        return "XOOPS_TadNews"
    if "school.tc.edu.tw" in u or "open-message" in h:
        return "TC_OpenMessage"
    if "/nss/p/" in u or "/nss/module/" in h or "noticelisttitle" in h:
        return "NSS_SPA"
    if "wp-content" in h or "wp-json" in h:
        return "WordPress"
    if "sites.google.com" in u:
        return "GoogleSites"
    if "com_content" in h or "joomla" in h:
        return "Joomla"
    if "__viewstate" in h or ".aspx" in u or ".asp" in u:
        return "ASP_Classic_or_Net"
    return "Generic_HTML"


def _extract_date_near(el) -> str:
    # 1. 優先從外層列／卡片（如 RPage div.d-item / div.mtitle、表格 <tr>、<li>）抽取顯式日期元素 (.mdate / time / .date)
    cur = el.parent
    for _ in range(4):
        if not cur or not hasattr(cur, "select_one"):
            break
        d_el = cur.select_one(".mdate, time, .date, .post-date, .news-date, .pubdate")
        if d_el:
            dt_attr = (d_el.get("datetime") or "").strip()
            m_attr = DATE_RE.search(dt_attr) if dt_attr else None
            if m_attr:
                return m_attr.group(1)
            m_el = DATE_RE.search(d_el.get_text(" ", strip=True))
            if m_el:
                return m_el.group(1)
        if getattr(cur, "name", "") in ("tr", "li", "article"):
            break
        cls = " ".join(cur.get("class") or []).lower() if hasattr(cur, "get") else ""
        if any(k in cls for k in ("d-item", "listbs", "news-item", "row")):
            break
        cur = cur.parent

    # 2. 次選：依序往上掃描同列文字（<tr> / <li> / div.d-item），避免誤抓標題內的考試日
    cur = el.parent
    for _ in range(3):
        if not cur:
            break
        m2 = DATE_RE.search(cur.get_text(" ", strip=True)[:200])
        if m2:
            return m2.group(1)
        if getattr(cur, "name", "") in ("tr", "li", "article"):
            break
        cur = cur.parent

    # 3. 最後備援：連結本身文字
    m = DATE_RE.search(el.get_text(" ", strip=True))
    return m.group(1) if m else ""


def _is_nav_menu_anchor(a, title: str) -> bool:
    """判斷 <a> 是否為導覽列／頁首／頁尾之分類選單連結（而非具體招考公告）。"""
    # 若標題已有明確學年度或招考次別，屬於真正公告
    if re.search(r"(?:1[01]\d|20[12]\d)\s*(?:學年|年|-|/)|第\s*[一二三四五六七八九十\d]+\s*[次階招]", title):
        return False
    cur = a.parent
    for _ in range(4):
        if not cur:
            break
        tag_name = getattr(cur, "name", "")
        if tag_name in ("nav", "header", "footer"):
            return True
        cls = " ".join(cur.get("class") or []).lower() if hasattr(cur, "get") else ""
        el_id = (cur.get("id") or "").lower() if hasattr(cur, "get") else ""
        if any(k in cls or k in el_id for k in ("navbar", "nav-menu", "main-menu", "dropdown", "sidebar-menu", "sitemap")):
            return True
        cur = cur.parent
    return False


def _safe_netloc(url: str) -> str:
    try:
        return urlparse(url).netloc.lower()
    except ValueError:
        return ""


def _resolve_href(base_url: str, href: str) -> str:
    href = (href or "").strip()
    if not href or SKIP_HREF_RE.match(href):
        return ""
    if href.lower().startswith("javascript:"):
        return ""
    # 過濾學校管理者誤貼進 href 的大段文字、換行字元或過長畸形字串
    if len(href) > 1000 or "\n" in href or "\r" in href:
        return ""
    # 修正部分 Windows 舊校網路徑內含反斜線（如 news\2026pdf\xxx.pdf）
    href = href.replace("\\", "/")
    try:
        joined = urljoin(base_url, href)
        parsed = urlparse(joined)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return ""
        # 拒絕 netloc 含空白或中文誤貼文字的畸形 URL
        if any(ch.isspace() for ch in parsed.netloc) or "：" in parsed.netloc:
            return ""
        return joined
    except ValueError:
        return ""


_ONCLICK_URL_RE = re.compile(
    r"""(?:MM_openBrWindow|window\.open|openWin(?:dow)?|location\.href\s*=)\s*\(?\s*['"]([^'"]+)['"]""",
    re.I,
)


def _extract_onclick_url(a, base_url: str) -> str:
    """解析舊型校網（如士林高商）以 href='#' 搭配 onclick=\"MM_openBrWindow('https://...', ...)\" 開啟詳情頁的真實網址。"""
    for attr in ("onclick", "href", "data-url", "data-href"):
        val = (a.get(attr) or "").strip()
        if not val:
            continue
        m = _ONCLICK_URL_RE.search(val)
        if m:
            cand = _resolve_href(base_url, m.group(1))
            if cand:
                return cand
    return ""


def extract_announcements_from_html(
    html: str,
    page_url: str,
    school: School,
    cms: str,
    seen_urls: Set[str],
) -> List[Announcement]:
    """從單一 HTML 頁面中提取所有與教師甄選/代理/代課/兼課相關的連結公告（排除導覽列選單）。"""
    results: List[Announcement] = []
    soup = BeautifulSoup(html, "lxml")

    for a in soup.find_all("a", href=True):
        raw_title = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
        if not raw_title:
            raw_title = (a.get("title") or "").strip()
        title = clean_announcement_title(raw_title)
        if len(title) < 7 or len(title) > 220:
            continue
        if _is_nav_menu_anchor(a, title):
            continue
        if not is_teacher_recruitment_text(title, strict_action=True):
            continue

        full_url = _resolve_href(page_url, a["href"])
        if not full_url:
            full_url = _extract_onclick_url(a, page_url)
        if not full_url:
            full_url = page_url
        # 若連結直接指回首頁且標題極短，多為導覽按鈕而非實際公告
        if full_url.rstrip("/") == school.url.rstrip("/") and len(title) < 16:
            continue
        dedup_key = f"{school.code}|{canonical_title_key(title)}"
        if dedup_key in seen_urls:
            continue
        seen_urls.add(dedup_key)

        pub_date = _extract_date_near(a)
        results.append(
            Announcement(
                title=title,
                url=full_url,
                school_name=school.name,
                school_url=school.url,
                city=school.city,
                levels=list(school.levels),
                ownership=school.ownership,
                published_date=pub_date,
                source_type="school_cms",
                cms_detected=cms,
            )
        )
    return results


async def _adapter_ischool(
    engine: PoliteHttpEngine,
    base_url: str,
    html: str,
    school: School,
    seen_urls: Set[str],
) -> List[Announcement]:
    """數位果子 iSchool 專屬 JSON API 轉接器：直接向 news_query_json.php 查詢最新公告。"""
    results: List[Announcement] = []
    wids = list(dict.fromkeys(re.findall(r"WID_0_2_[A-Za-z0-9_]+", html)))
    if not wids:
        wids = list(dict.fromkeys(re.findall(r"WID_[0-9]+_[0-9]+_[A-Za-z0-9_]+", html)))
    if not wids:
        return results

    origin = f"{urlparse(base_url).scheme}://{urlparse(base_url).netloc}"
    api_url = f"{origin}/ischool/widget/site_news/news_query_json.php"

    for wid in wids[:3]:
        # 先抓取最新 40 筆公告，並視情況加查「甄選」「代理」「代課」關鍵字
        for kw in ("", "甄選", "代理", "代課"):
            res = await engine.fetch(
                api_url,
                method="POST",
                data={
                    "field": "time",
                    "order": "DESC",
                    "pageNum": "0",
                    "maxRows": "40" if kw == "" else "20",
                    "keyword": kw,
                    "uid": wid,
                    "tf": "1",
                    "auth_type": "user",
                },
                allow_url_healing=False,
                check_robots=False,
            )
            if res.status != CrawlStatus.OK or not res.text.strip().startswith("["):
                continue
            try:
                items = json.loads(res.text)
            except json.JSONDecodeError:
                continue
            if len(items) <= 1:
                continue
            for row in items[1:]:
                if not isinstance(row, dict):
                    continue
                title = (row.get("title") or "").strip()
                if not is_teacher_recruitment_text(title):
                    continue
                nid = str(row.get("newsId") or "").strip()
                link = (
                    f"{origin}/ischool/public/news_view/show.php?nid={nid}"
                    if nid
                    else base_url
                )
                dedup_key = f"{school.code}|{title[:45]}|{link}"
                if dedup_key in seen_urls:
                    continue
                seen_urls.add(dedup_key)
                results.append(
                    Announcement(
                        title=title,
                        url=link,
                        school_name=school.name,
                        school_url=school.url,
                        city=school.city,
                        levels=list(school.levels),
                        ownership=school.ownership,
                        published_date=str(row.get("time") or ""),
                        source_type="school_cms",
                        cms_detected="iSchool_JSON_API",
                    )
                )
            # 若此 WID 已成功取回公告（totalRows > 0），只需對此主佈告欄查詢即可
            if items and isinstance(items[0], dict) and int(items[0].get("totalRows", 0)) > 0:
                continue
            else:
                break
        if results:
            break
    return results


async def _adapter_wordpress(
    engine: PoliteHttpEngine,
    base_url: str,
    school: School,
    seen_urls: Set[str],
) -> List[Announcement]:
    """WordPress REST API (/wp-json/wp/v2/posts) 轉接器。"""
    results: List[Announcement] = []
    origin = f"{urlparse(base_url).scheme}://{urlparse(base_url).netloc}"
    api_url = f"{origin}/wp-json/wp/v2/posts?per_page=40&_fields=date,link,title"
    res = await engine.fetch(api_url, allow_url_healing=False, check_robots=False)
    if res.status != CrawlStatus.OK or not res.text.strip().startswith("["):
        return results
    try:
        posts = json.loads(res.text)
    except json.JSONDecodeError:
        return results

    for post in posts:
        if not isinstance(post, dict):
            continue
        raw_title = post.get("title", {})
        title = raw_title.get("rendered", "") if isinstance(raw_title, dict) else str(raw_title)
        title = re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", title))).strip()
        if not is_teacher_recruitment_text(title):
            continue
        link = post.get("link") or base_url
        dedup_key = f"{school.code}|{title[:45]}|{link}"
        if dedup_key in seen_urls:
            continue
        seen_urls.add(dedup_key)
        results.append(
            Announcement(
                title=title,
                url=link,
                school_name=school.name,
                school_url=school.url,
                city=school.city,
                levels=list(school.levels),
                ownership=school.ownership,
                published_date=str(post.get("date") or "")[:10],
                source_type="school_cms",
                cms_detected="WordPress_REST",
            )
        )
    return results


async def _adapter_rss(
    engine: PoliteHttpEngine,
    base_url: str,
    html: str,
    school: School,
    cms: str,
    seen_urls: Set[str],
) -> List[Announcement]:
    """RSS / Atom Feed 轉接器（適用於 TadNews / WordPress / Drupal / Joomla）。"""
    results: List[Announcement] = []
    soup = BeautifulSoup(html, "lxml")
    feeds: List[str] = []
    for link in soup.find_all("link", rel=re.compile("alternate", re.I)):
        ltype = (link.get("type") or "").lower()
        if "rss" in ltype or "atom" in ltype or "xml" in ltype:
            href = _resolve_href(base_url, link.get("href", ""))
            if href and href not in feeds:
                feeds.append(href)
    if cms == "XOOPS_TadNews":
        origin = f"{urlparse(base_url).scheme}://{urlparse(base_url).netloc}"
        feeds.append(f"{origin}/modules/tadnews/rss.php")

    for feed_url in feeds[:2]:
        res = await engine.fetch(feed_url, allow_url_healing=False, check_robots=False)
        if res.status != CrawlStatus.OK or "<" not in res.text[:200]:
            continue
        try:
            root = ET.fromstring(res.text.encode("utf-8", errors="ignore"))
        except ET.ParseError:
            continue
        for item in root.findall(".//item")[:60]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or base_url).strip()
            pub = (item.findtext("pubDate") or "").strip()[:16]
            if not is_teacher_recruitment_text(title):
                continue
            dedup_key = f"{school.code}|{title[:45]}|{link}"
            if dedup_key in seen_urls:
                continue
            seen_urls.add(dedup_key)
            results.append(
                Announcement(
                    title=title,
                    url=link,
                    school_name=school.name,
                    school_url=school.url,
                    city=school.city,
                    levels=list(school.levels),
                    ownership=school.ownership,
                    published_date=pub,
                    source_type="school_cms",
                    cms_detected=f"{cms}_RSS",
                )
            )
    return results


async def _follow_iframes_and_notice_pages(
    engine: PoliteHttpEngine,
    base_url: str,
    html: str,
    school: School,
    cms: str,
    seen_urls: Set[str],
    max_subpages: int = 3,
) -> List[Announcement]:
    """追蹤公告 iframe 以及 1-hop 站內「最新消息 / 公告 / 人事 / 甄選」分頁。"""
    results: List[Announcement] = []
    soup = BeautifulSoup(html, "lxml")
    base_host = _safe_netloc(base_url)
    sub_urls: List[str] = []

    # 1. 收集可能包含佈告欄的 iframe（排除 YouTube / Google Calendar / GTM / 空氣品質小工具）
    for iframe in soup.find_all("iframe", src=True):
        src = _resolve_href(base_url, iframe["src"])
        if not src:
            continue
        low = src.lower()
        if any(skip in low for skip in ("youtube.com", "googletagmanager", "calendar.google", "airtw.moenv", "facebook.com", "maps.google")):
            continue
        src_host = _safe_netloc(src)
        if src_host and (base_host in src_host or ".edu.tw" in src_host):
            if src not in sub_urls:
                sub_urls.append(src)

    # 2. 收集高機率的公告 / 甄選 / 人事分頁連結（即使位於導覽列也積極追蹤，確保不漏抓教師甄選專區）
    candidates: List[Tuple[int, str]] = []
    for a in soup.find_all("a", href=True):
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        href = _resolve_href(base_url, a["href"])
        if not href or href == base_url:
            continue
        if _safe_netloc(href) != base_host:
            continue
        # 跳過純檔案下載連結，僅追蹤列表／專區網頁
        if re.search(r"\.(?:pdf|doc|docx|xls|xlsx|ppt|pptx|zip|rar|jpg|jpeg|png|gif|mp4)(?:\?|$)", href, re.I):
            continue
        score = 0
        if PRIORITY_RECRUIT_PAGE_RE.search(txt):
            score += 8
        elif NOTICE_PAGE_TEXT_RE.search(txt):
            score += 3
        if NOTICE_PAGE_HREF_RE.search(href):
            score += 2
        if score >= 3:
            candidates.append((score, href))

    candidates.sort(key=lambda x: -x[0])
    for _, u in candidates:
        if u not in sub_urls:
            sub_urls.append(u)
        if len(sub_urls) >= max_subpages:
            break

    # 3. 針對臺中市學校額外支援集中開放訊息頁面
    if school.city == "臺中市" and len(sub_urls) < max_subpages:
        tc_msg_url = f"https://school.tc.edu.tw/open-message/{school.code}"
        if tc_msg_url not in sub_urls:
            sub_urls.append(tc_msg_url)

    targets = sub_urls[:max_subpages]
    if targets:
        responses = await asyncio.gather(
            *(engine.fetch(sub, allow_url_healing=False, check_robots=False) for sub in targets),
            return_exceptions=True,
        )
        for res in responses:
            if isinstance(res, Exception):
                continue
            if res.status == CrawlStatus.OK and res.text:
                results.extend(extract_announcements_from_html(res.text, res.final_url, school, cms, seen_urls))

    return results


async def _adapter_playwright_spa(
    url: str,
    school: School,
    cms: str,
    seen_urls: Set[str],
    timeout_ms: int = 12000,
) -> List[Announcement]:
    """Tier 3: 僅針對非封鎖之 Vue/NSS SPA 校網使用 Playwright 渲染 DOM 後解析。"""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return []

    results: List[Announcement] = []
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(ignore_https_errors=True, locale="zh-TW")
            page = await context.new_page()
            await page.goto(url, wait_until="networkidle", timeout=timeout_ms)
            html = await page.content()
            await browser.close()
        results.extend(extract_announcements_from_html(html, url, school, f"{cms}_Playwright", seen_urls))
    except Exception:
        pass
    return results


async def _adapter_rpage(
    engine: PoliteHttpEngine,
    base_url: str,
    html: str,
    school: School,
    seen_urls: Set[str],
) -> List[Announcement]:
    """
    威朋 RPage AJAX 與靜態分類頁雙軌並行轉接器（v5.3）：
    1. 先探測第 1 個模組確認該校支援 mobileloadmod 或需回退 `/p/403-<site_id>-<N>-1.php?Lang=zh-tw`。
    2. 其餘最多 8 個模組直接以 `asyncio.gather` 並行抓取，單校 RPage 擷取速度提升 4~6 倍！
    """
    results: List[Announcement] = []
    m_site = re.search(r"/p/40[36]-(\d{3,5})-", html)
    site_id = m_site.group(1) if m_site else "1000"

    ajax_paths = list(
        dict.fromkeys(
            re.findall(
                r"hajaxOpenUrl\(\s*['\"]([^'\"]*Action=mobileloadmod[^'\"]*)['\"]",
                html,
                re.I,
            )
        )
    )
    rcg_paths = [p for p in ajax_paths if "rcg" in p.lower() or "pt_" in p.lower()]
    if not rcg_paths:
        rcg_paths = ajax_paths
    rcg_paths = rcg_paths[:9]
    if not rcg_paths:
        return results

    def _parse_nbr(rel: str) -> str:
        m = re.search(r"Nbr=(\d+)", rel, re.I)
        return m.group(1) if m else ""

    # 1. 探測第 1 個模組，判定該校走 mobileloadmod 還是靜態分類頁 /p/403
    first_rel = rcg_paths[0]
    first_nbr = _parse_nbr(first_rel)
    use_cat403 = False
    first_ajax = _resolve_href(base_url, first_rel)
    if first_ajax:
        r0 = await engine.fetch(first_ajax, allow_url_healing=False, check_robots=False)
        if r0.status == CrawlStatus.OK and len(r0.text) >= 120:
            results.extend(extract_announcements_from_html(r0.text, base_url, school, "RPage_AJAX", seen_urls))
        else:
            use_cat403 = True

    # 2. 並行抓取剩餘模組（含第 1 個若需回退 /p/403）
    batch_urls: List[Tuple[str, str]] = []  # (url, cms_tag)
    seen_batch: Set[str] = set()
    if use_cat403 and first_nbr:
        u = _resolve_href(base_url, f"/p/403-{site_id}-{first_nbr}-1.php?Lang=zh-tw")
        if u and u not in seen_batch:
            seen_batch.add(u)
            batch_urls.append((u, "RPage_Cat403"))

    for rel in rcg_paths[1:]:
        nbr = _parse_nbr(rel)
        if use_cat403 and nbr:
            u = _resolve_href(base_url, f"/p/403-{site_id}-{nbr}-1.php?Lang=zh-tw")
            tag = "RPage_Cat403"
        else:
            u = _resolve_href(base_url, rel)
            tag = "RPage_AJAX"
        if u and u not in seen_batch:
            seen_batch.add(u)
            batch_urls.append((u, tag))

    if batch_urls:
        res_list = await asyncio.gather(
            *(engine.fetch(u, allow_url_healing=False, check_robots=False) for u, _ in batch_urls),
            return_exceptions=True,
        )
        for (u, tag), res in zip(batch_urls, res_list):
            if isinstance(res, Exception):
                continue
            if res.status == CrawlStatus.OK and res.text:
                results.extend(extract_announcements_from_html(res.text, u if tag == "RPage_Cat403" else base_url, school, tag, seen_urls))

    return results


async def _adapter_nss(
    engine: PoliteHttpEngine,
    base_url: str,
    html: str,
    school: School,
    seen_urls: Set[str],
) -> List[Announcement]:
    """
    全誼 NSS 校園雲端網專屬 JSON API 轉接器（免 Playwright，純 HTTP 0.3 秒直取）：
    1. 從頁面原始碼定位佈告欄模組 ID (5abf2d62aa93092cee58ceb4) 對應之 sid。
    2. 查詢 /single 取得所有分類，自動鎖定「教師甄選專區／徵才／人事」之 classId。
    3. 呼叫 /find 直接取得最新招考公告、內文與 data.ext 內嵌簡章 PDF 連結！
    """
    results: List[Announcement] = []
    parsed = urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    m_site = re.search(r"/nss/s/([^/?#]+)", parsed.path)
    site_path = m_site.group(1) if m_site else "main"

    # 從原始 HTML 擷取佈告欄模組 (5abf2d62aa93092cee58ceb4) 的所有 sid
    raw_pairs = re.findall(
        r'"sid"\s*:\s*"([A-Za-z0-9]+)"[^}]{0,180}"mid"\s*:\s*"5abf2d62aa93092cee58ceb4"|'
        r'"mid"\s*:\s*"5abf2d62aa93092cee58ceb4"[^}]{0,180}"sid"\s*:\s*"([A-Za-z0-9]+)"',
        html,
    )
    sids = list(dict.fromkeys(a or b for a, b in raw_pairs if (a or b)))
    if not sids:
        return results

    mod_base = f"{origin}/nss/site/{site_path}/storage/5abf2d62aa93092cee58ceb4"
    RECRUIT_CAT_RE = re.compile(r"(?:教師甄選|教甄|甄選|徵才|人事|代理|代課)")

    def _consume_items(items: list, sid: str, strict_action: bool) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            d = item.get("data") or {}
            if not isinstance(d, dict):
                continue
            raw_title = (d.get("name") or "").strip()
            title = clean_announcement_title(raw_title)
            if not title or not is_teacher_recruitment_text(title, strict_action=strict_action):
                continue

            # 解析發布日與純文字內文
            pub_date = str(d.get("topBasedOnDate") or d.get("updateAt") or item.get("ctime") or "")[:10]
            content_html = str(d.get("content") or "")
            content_txt = re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", content_html))).strip()

            # 建立全誼 NSS 真實公告內文頁網址（/nss/{site}/freeze/5abf2d62aa93092cee58ceb4/{sid}/{_id}）
            item_id = str(item.get("_id") or item.get("id") or "").strip()
            page_url = (
                f"{origin}/nss/{site_path}/freeze/5abf2d62aa93092cee58ceb4/{sid}/{item_id}"
                if item_id
                else base_url
            )

            # 完整保存 data.ext 內所有附加檔案（PDF 簡章、ODT、DOCX 等）至 attachment_urls
            ext_list = d.get("ext") or []
            attachments: List[dict] = []
            seen_att: Set[str] = set()
            attach_names: List[str] = []
            if isinstance(ext_list, list):
                for ef in ext_list:
                    if not isinstance(ef, dict):
                        continue
                    en = str(ef.get("name") or "").strip()
                    eu = _resolve_href(origin, str(ef.get("url") or ""))
                    if en:
                        attach_names.append(en)
                    if eu and eu not in seen_att:
                        seen_att.add(eu)
                        attachments.append({"name": en or eu.rsplit("/", 1)[-1] or "附加檔案", "url": eu})

            dedup_key = f"{school.code}|{canonical_title_key(title)}"
            if dedup_key in seen_urls:
                continue
            seen_urls.add(dedup_key)

            snippet_parts = [p for p in (content_txt[:200], ("【附件】" + " / ".join(attach_names[:4])) if attach_names else "") if p]
            results.append(
                Announcement(
                    title=title,
                    url=page_url,
                    school_name=school.name,
                    school_url=school.url,
                    city=school.city,
                    levels=list(school.levels),
                    ownership=school.ownership,
                    published_date=pub_date,
                    source_type="school_cms",
                    cms_detected="NSS_JSON_API",
                    snippet=" ".join(snippet_parts)[:260],
                    body_text=content_txt[:3000],
                    body_fetched=bool(content_txt),
                    attachment_urls=attachments[:8],
                )
            )

    for sid in sids[:3]:
        # 1. 先取分類列表，找有沒有專屬「教師甄選專區」classId
        cat_res = await engine.fetch(
            f"{mod_base}/{sid}/single?vector=private&static=false",
            allow_url_healing=False,
            check_robots=False,
        )
        target_class_ids: List[str] = []
        if cat_res.status == CrawlStatus.OK and cat_res.text.strip().startswith("{"):
            try:
                cdata = json.loads(cat_res.text).get("data", {}).get("data", {})
                classes = cdata.get("class") or []
                for c in classes:
                    if isinstance(c, dict) and RECRUIT_CAT_RE.search(str(c.get("name") or "")):
                        cid = str(c.get("id") or "")
                        if cid:
                            target_class_ids.append(cid)
            except Exception:
                pass

        find_url = f"{mod_base}/{sid}/find"
        # 2. 優先查詢「教師甄選專區」分類（完整抓回最近 30 筆！）
        for cid in target_class_ids[:2]:
            payload = {
                "option": {
                    "number": 30,
                    "page": 1,
                    "sort": {"stime": -1, "ctime": -1},
                    "query": [{"match": {"classId": cid, "released": True, "status": "passed", "show": True}}],
                },
                "vector": "private",
                "static": False,
            }
            f_res = await engine.fetch(find_url, method="POST", json_body=payload, allow_url_healing=False, check_robots=False)
            if f_res.status == CrawlStatus.OK and f_res.text.strip().startswith("{"):
                try:
                    items = json.loads(f_res.text).get("data", {}).get("result") or []
                    _consume_items(items, sid, strict_action=False)
                except Exception:
                    pass

        # 3. 同時掃描全校最新 40 筆公告（避免部分學校沒設教師甄選專區、直接發在行政公告）
        payload_all = {
            "option": {
                "number": 40,
                "page": 1,
                "sort": {"stime": -1, "ctime": -1},
                "query": [{"match": {"released": True, "status": "passed", "show": True}}],
            },
            "vector": "private",
            "static": False,
        }
        f_all = await engine.fetch(find_url, method="POST", json_body=payload_all, allow_url_healing=False, check_robots=False)
        if f_all.status == CrawlStatus.OK and f_all.text.strip().startswith("{"):
            try:
                items = json.loads(f_all.text).get("data", {}).get("result") or []
                _consume_items(items, sid, strict_action=True)
            except Exception:
                pass

        if results:
            break

    return results


_META_REFRESH_RE = re.compile(
    r"<meta[^>]+http-equiv\s*=\s*[\"']?refresh[\"']?[^>]*content\s*=\s*[\"']?\s*\d+\s*;\s*url\s*=\s*([^\"'>\s]+)",
    re.I,
)
_META_REFRESH_REV_RE = re.compile(
    r"<meta[^>]+content\s*=\s*[\"']?\s*\d+\s*;\s*url\s*=\s*([^\"'>\s]+)[\"']?[^>]*http-equiv\s*=\s*[\"']?refresh[\"']?",
    re.I,
)
_JS_REDIRECT_RE = re.compile(
    r"(?:window\.location(?:\.href)?|location\.href|top\.location(?:\.href)?|location\.replace)\s*(?:=|\()\s*[\"']([^\"']+)[\"']",
    re.I,
)
_FRAME_SRC_RE = re.compile(r"<frame[^>]+src\s*=\s*[\"']([^\"']+)[\"']", re.I)


def _extract_client_redirect(html: str, current_url: str) -> Optional[str]:
    """偵測校網首頁的 <meta http-equiv=refresh>、短頁 JS 轉址或 <frameset> 主框架位址。"""
    if not html:
        return None
    target = None
    m = _META_REFRESH_RE.search(html) or _META_REFRESH_REV_RE.search(html)
    if m:
        target = m.group(1).strip().strip("'\"")
    elif len(html) < 2800:
        jm = _JS_REDIRECT_RE.search(html)
        if jm:
            target = jm.group(1).strip()
        elif "<frameset" in html.lower():
            fm = _FRAME_SRC_RE.search(html)
            if fm:
                target = fm.group(1).strip()
    if not target or target.startswith(("#", "javascript:", "mailto:")):
        return None
    resolved = _resolve_href(current_url, target)
    if not resolved or resolved.rstrip("/") == current_url.rstrip("/"):
        return None
    return resolved


import hashlib as _hashlib

_VOLATILE_HTML_RE = re.compile(
    r"(?:"
    r"(?:點閱數|瀏覽人數|總訪客數|訪客數|線上人數|瀏覽次數|人氣)\s*[:：]?\s*\d[\d,]*|"
    r"(?:name|id)=[\"'](?:__VIEWSTATE|__EVENTVALIDATION|csrf|_token|nonce)[\"'][^>]{0,400}|"
    r"\b20\d{2}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?\b|"
    r"<!--[\s\S]*?-->"
    r")",
    re.I,
)


def _normalized_page_hash(html: str) -> str:
    """剝除動態訪客數、時間戳與 CSRF/ViewState token 後計算頁面內容指紋（SHA-256 前 24 碼）。"""
    if not html:
        return ""
    cleaned = _VOLATILE_HTML_RE.sub(" ", html)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return _hashlib.sha256(cleaned.encode("utf-8", "ignore")).hexdigest()[:24]


async def crawl_school(
    engine: PoliteHttpEngine,
    school: School,
    enable_js_fallback: bool = False,
    max_subpages: int = 3,
    prior_state: Optional[dict] = None,
) -> Tuple[List[Announcement], SiteCrawlReport]:
    """
    執行單一學校的公告擷取流程（支援增量檢查）：
    - 若提供 prior_state（上次記憶的 final_url、ETag、Last-Modified、content_hash）：
      1. 優先對已知 final_url 發送 If-None-Match / If-Modified-Since，若獲 HTTP 304 立刻略過。
      2. 若靜態校網頁面正規化指紋與上次完全一致，直接略過所有子頁／iframe／RSS 解析。
    """
    try:
        target_url = (prior_state or {}).get("final_url") or school.url
        cond_etag = str((prior_state or {}).get("etag") or "")
        cond_lm = str((prior_state or {}).get("last_modified") or "")

        res = await engine.fetch(
            target_url,
            allow_url_healing=(target_url == school.url),
            check_robots=(prior_state is None),
            etag=cond_etag,
            last_modified=cond_lm,
        )
        # 若先前記憶的 final_url 失效（非 200/304），自動回退至學校原始網址重試
        if target_url != school.url and res.status not in (CrawlStatus.OK, CrawlStatus.NOT_MODIFIED):
            res = await engine.fetch(school.url, allow_url_healing=True, check_robots=True)

        if res.status == CrawlStatus.NOT_MODIFIED:
            report = SiteCrawlReport(
                school_code=school.code,
                school_name=school.name,
                url=school.url,
                final_url=res.final_url or target_url,
                status=CrawlStatus.NOT_MODIFIED,
                cms=str((prior_state or {}).get("cms") or ""),
                http_status=304,
                ssl_fallback=res.ssl_fallback,
                announcements_found=0,
                elapsed_ms=res.elapsed_ms,
                etag=res.etag or cond_etag,
                last_modified=res.last_modified or cond_lm,
                content_hash=str((prior_state or {}).get("content_hash") or ""),
                changed=False,
            )
            return [], report

        if res.status != CrawlStatus.OK:
            report = SiteCrawlReport(
                school_code=school.code,
                school_name=school.name,
                url=school.url,
                final_url=res.final_url,
                status=res.status,
                http_status=res.http_status,
                ssl_fallback=res.ssl_fallback,
                elapsed_ms=res.elapsed_ms,
                error=res.error,
                changed=False,
            )
            return [], report

        # 追蹤台灣眾多國立高中職首頁常見的 <meta http-equiv=refresh content="0;url=home|ischool"> 或短頁 JS 轉址（最多 2 跳）
        for _ in range(2):
            redir = _extract_client_redirect(res.text, res.final_url or school.url)
            if not redir:
                break
            r_next = await engine.fetch(redir, allow_url_healing=False, check_robots=False)
            if r_next.status == CrawlStatus.OK and r_next.text:
                res = r_next
            else:
                break

        cms = detect_cms_type(res.final_url, res.text)
        page_hash = _normalized_page_hash(res.text)

        # 非動態 AJAX/SPA 校網：若頁面正規化指紋與前次完全一致，直接判定無變動，省去所有子頁／RSS 請求
        prior_hash = str((prior_state or {}).get("content_hash") or "")
        if (
            prior_state
            and prior_hash
            and page_hash == prior_hash
            and cms not in ("NSS_SPA", "RPage", "iSchool", "WordPress")
        ):
            report = SiteCrawlReport(
                school_code=school.code,
                school_name=school.name,
                url=school.url,
                final_url=res.final_url,
                status=CrawlStatus.NOT_MODIFIED,
                cms=cms,
                http_status=res.http_status,
                ssl_fallback=res.ssl_fallback,
                announcements_found=0,
                elapsed_ms=res.elapsed_ms,
                etag=res.etag,
                last_modified=res.last_modified,
                content_hash=page_hash,
                changed=False,
            )
            return [], report

        seen_urls: Set[str] = set()
        anns: List[Announcement] = []

        # Tier 1: CMS 專屬結構化 API / AJAX 模組
        if cms == "iSchool":
            anns.extend(await _adapter_ischool(engine, res.final_url, res.text, school, seen_urls))
        elif cms == "RPage":
            anns.extend(await _adapter_rpage(engine, res.final_url, res.text, school, seen_urls))
        elif cms == "NSS_SPA":
            anns.extend(await _adapter_nss(engine, res.final_url, res.text, school, seen_urls))
        elif cms == "WordPress":
            anns.extend(await _adapter_wordpress(engine, res.final_url, school, seen_urls))

        # Tier 2: 首頁 HTML 解析 + RSS + iframe & 1-hop 公告／教師甄選專區追蹤
        if cms != "NSS_SPA":
            anns.extend(extract_announcements_from_html(res.text, res.final_url, school, cms, seen_urls))
            if cms != "RPage":
                anns.extend(await _adapter_rss(engine, res.final_url, res.text, school, cms, seen_urls))
            if (
                not anns
                or PRIORITY_RECRUIT_PAGE_RE.search(res.text)
                or cms in ("Generic_HTML", "ASP_Classic_or_Net", "XOOPS_TadNews", "TC_OpenMessage")
            ):
                eff_subpages = 1 if (cms == "RPage" and anns) else max_subpages
                anns.extend(
                    await _follow_iframes_and_notice_pages(
                        engine, res.final_url, res.text, school, cms, seen_urls, max_subpages=eff_subpages
                    )
                )

        # Tier 3: 若為 NSS/Vue SPA 且純 HTTP API 擷取為空，才啟用 Playwright 渲染備援
        if enable_js_fallback and not anns and cms == "NSS_SPA":
            anns.extend(await _adapter_playwright_spa(res.final_url, school, cms, seen_urls))

        report = SiteCrawlReport(
            school_code=school.code,
            school_name=school.name,
            url=school.url,
            final_url=res.final_url,
            status=CrawlStatus.OK if anns else CrawlStatus.EMPTY,
            cms=cms,
            http_status=res.http_status,
            ssl_fallback=res.ssl_fallback,
            announcements_found=len(anns),
            elapsed_ms=res.elapsed_ms,
            etag=res.etag,
            last_modified=res.last_modified,
            content_hash=page_hash,
            changed=True,
        )
        return anns, report
    except Exception as exc:
        report = SiteCrawlReport(
            school_code=school.code,
            school_name=school.name,
            url=school.url,
            final_url=school.url,
            status=CrawlStatus.NETWORK_ERROR,
            error=f"{type(exc).__name__}: {str(exc)[:100]}",
            changed=False,
        )
        return [], report
