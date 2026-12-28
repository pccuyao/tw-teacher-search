"""
嚴謹線上／線下公告去重、正規化與品質合併驗證引擎（v5.7）。

解決跨版本升級（AppData 永久庫 ∪ 新版種子）、跨裝置同步（本機 ∪ 線上 GitHub）、
以及同則公告以不同形態出現（http vs https、www vs 非 www、?Lang=zh-tw 雜訊參數、
校網詳情頁 vs 縣市平台列表頁、HTML 公告頁 vs .odt/.pdf 附檔連結）所導致的重複問題：

雙層嚴謹比對鍵：
  1. 正規化詳情網址鍵 `canonical_url_key(url)`（排除共用列表頁）
  2. 正規化「縣市＋標準校名＋語意標題＋招次／學期」鍵 `canonical_content_key(ann)`

衝突合併原則（絕不降級資料品質）：
  - 優先保留單筆詳情 HTML 網址（優於共用列表頁與純檔案連結）
  - 保留較長且乾淨的 HTML 內文與 PDF 內文
  - 保留合法 ISO 發布日期（若兩者皆有日期且相距 ≤ 45 天，取較早之原始公告日）
  - 聯集合併附件清單、多來源驗證標記（verified_sources）、級別、類別與學期
"""

from __future__ import annotations

import hashlib
import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse

from .classifier import (
    _is_shared_list_url,
    clean_announcement_title,
    normalize_published_date,
    normalize_text,
)
from .models import Announcement

# 不影響公告內容的網址追蹤／語系／快取參數
_NOISE_QUERY_KEYS = {
    "lang", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "phpsessid", "jsessionid", "nocache", "t", "ts", "_", "rnd", "v",
}

_FILE_EXT_RE = re.compile(r"\.(?:pdf|odt|ods|doc|docx|xls|xlsx|zip|rar)$", re.I)

_SCHOOL_PREFIX_RE = re.compile(
    r"^(?:(?:臺北|新北|桃園|臺中|臺南|高雄|基隆|新竹|嘉義|苗栗|彰化|南投|雲林|屏東|宜蘭|花蓮|臺東|澎湖|金門|連江)[市縣]?)?"
    r"(?:國立|市立|縣立|私立|立)?"
)

# 僅去除標題前後純裝飾性標籤／日期戳記／檔案副檔名，保留「第N次」「第N招」「115-2」等關鍵辨識語意
_LEADING_TAG_RE = re.compile(
    r"^(?:"
    r"[\[【\(（]\s*(?:轉知|公告|最新公告|置頂|重要|急件|教師甄選|甄選公告|鐘點教師甄選|代理教師甄選|代課教師甄選|人事室|教務處|徵才|更新|更正|修正|20\d{2}[/\-\.]\d{1,2}[/\-\.]\d{1,2}|1\d{2}[/\-\.]\d{1,2}[/\-\.]\d{1,2}|1\d{6})\s*[\]】\)）]\s*"
    r"|(?:20\d{2}[/\-\.]\d{1,2}[/\-\.]\d{1,2}|1\d{2}[/\-\.]\d{1,2}[/\-\.]\d{1,2})\s*"
    r")+",
    re.I,
)
_TRAILING_TAG_RE = re.compile(
    r"(?:"
    r"\s*[\(（\[【]\s*(?:20\d{2}[/\-\.]?\d{1,2}[/\-\.]?\d{1,2}|1\d{2}[/\-\.]?\d{1,2}[/\-\.]?\d{1,2}|1\d{6}|另開新視窗|新視窗開啟檔案)\s*[\)）\]】]"
    r"|\.(?:pdf|odt|docx?|xlsx?|zip)"
    r"|\s+_\d{4}"
    r")+$",
    re.I,
)


def canonical_url_key(url: str) -> str:
    """
    將單筆公告網址正規化為唯一比對鍵；若為共用列表頁或空網址回傳空字串。
    統一 http/https、移除 www.、移除預設埠號與無關查詢參數、對參數排序。
    """
    raw = (url or "").strip()
    if not raw or not raw.lower().startswith(("http://", "https://")):
        return ""
    if _is_shared_list_url(raw):
        return ""
    try:
        p = urlparse(raw)
    except ValueError:
        return ""
    host = (p.hostname or "").lower()
    if not host:
        return ""
    if host.startswith("www."):
        host = host[4:]
    port = p.port
    if port and port not in (80, 443):
        host = f"{host}:{port}"

    path = re.sub(r"/{2,}", "/", p.path or "/").rstrip("/")
    # RPage /p/406-1000-17316,r11.php 與 /p/406-1000-17316.php 指向同一篇公告
    path_l = path.lower()
    m_rpage = re.match(r"^(/p/40[56]-\d+-\d+)(?:,r\d+)?(\.php)$", path_l)
    if m_rpage:
        path_l = f"{m_rpage.group(1)}{m_rpage.group(2)}"

    # 過濾雜訊查詢參數並排序
    q_pairs = []
    for k, v in parse_qsl(p.query, keep_blank_values=False):
        kl = k.lower().strip()
        if kl in _NOISE_QUERY_KEYS:
            continue
        q_pairs.append((kl, v.strip()))
    q_pairs.sort()
    q_str = urlencode(q_pairs)
    return f"{host}{path_l}{'?' + q_str if q_str else ''}"


def canonical_school_short(name: str) -> str:
    """將校名正規化為精簡比對鍵（例：新北市立中和國民中學 -> 中和國中）。"""
    if not name or name.strip() in ("(詳公告)", "未知學校"):
        return ""
    s = normalize_text(name).replace("台", "臺")
    s = re.sub(r"\s+", "", s)
    s = s.replace("國民中小學", "國中小").replace("國民中學", "國中").replace("國民小學", "國小")
    s = s.replace("高級中等學校", "高中").replace("高級中學", "高中")
    s = s.replace("高級工業職業學校", "高工").replace("高級商業職業學校", "高商")
    s = _SCHOOL_PREFIX_RE.sub("", s)
    return s.lower()


def canonical_semantic_title(title: str, school_short: str = "") -> str:
    """
    將公告標題正規化為嚴謹語意去重鍵：
    - 去除首尾裝飾標籤與副檔名（例如 `.odt` 與 HTML 頁合併）
    - 去除重複出現於標題前段的縣市與校名
    - 保留學年度、上下學期、第N次、第N招與科別關鍵詞（絕不誤併不同招次）
    """
    t = clean_announcement_title(title or "")
    t = normalize_text(t).replace("台", "臺")
    t = _LEADING_TAG_RE.sub("", t).strip()
    t = _TRAILING_TAG_RE.sub("", t).strip()
    # 統一學期與學校全稱寫法（第二學期 -> 第2學期、國民中學 -> 國中、國民小學 -> 國小、高級中學 -> 高中）
    t = t.replace("第一學期", "第1學期").replace("第二學期", "第2學期")
    t = t.replace("上學期", "第1學期").replace("下學期", "第2學期")
    t = t.replace("國民中小學", "國中小").replace("國民中學", "國中").replace("國民小學", "國小")
    t = t.replace("高級中等學校", "高中").replace("高級中學", "高中")
    t = re.sub(r"[\s\-_—–·‧・:：;；,，、。!！?？「」『』《》〈〉\"'`()（）\[\]【】/\\]+", "", t).lower()
    # 若標題開頭帶有與 school_short 重複的縣市／校名，正規化移除前綴（避免「新北市立中和國民中學115...」與「115...」判定為不同）
    if school_short and len(school_short) >= 3:
        t = re.sub(
            r"^(?:[\u4e00-\u9fff]{2,6}[市縣]?)?(?:[\u4e00-\u9fff]{1,4}[區鄉鎮市])?(?:國立|市立|縣立|私立|立)?"
            + re.escape(school_short),
            "",
            t,
        )
    return t[:72]


def canonical_content_key(ann: Announcement) -> str:
    """組合 (縣市, 正規化校名, 正規化語意標題) 作為跨來源嚴謹去重鍵。"""
    city = normalize_text(ann.city or "").replace("台", "臺").strip()
    sch = canonical_school_short(ann.school_name or "")
    tkey = canonical_semantic_title(ann.title or "", sch)
    if not tkey:
        return ""
    # 若缺校名但有網址網域，以網域輔助區分避免不同學校的通用標題互併
    if not sch and ann.url:
        host = (urlparse(ann.url).hostname or "").lower().removeprefix("www.")
        sch = f"@{host}" if host else ""
    return f"{city}|{sch}|{tkey}"


def _url_quality_rank(url: str) -> int:
    """評估網址品質：單筆 HTML 詳情頁(3) > 直連簡章檔(2) > 共用列表頁(1) > 空(0)。"""
    u = (url or "").strip()
    if not u or not u.lower().startswith(("http://", "https://")):
        return 0
    if _is_shared_list_url(u):
        return 1
    path = (urlparse(u).path or "").lower()
    if _FILE_EXT_RE.search(path):
        return 2
    return 3


def _prefer_iso_date(d1: str, d2: str) -> str:
    iso1 = normalize_published_date(d1) if d1 else ""
    iso2 = normalize_published_date(d2) if d2 else ""
    if iso1 and iso2:
        # 若日期都在合理範圍內，保留較新但不偏離過遠者；同月內優先較早之原始發布日
        return min(iso1, iso2) if iso1[:7] == iso2[:7] else max(iso1, iso2)
    return iso1 or iso2


def compute_announcement_uid(ann: Announcement) -> str:
    """產生跨版本穩定、確定性的公告唯一識別碼（16 碼 SHA-256 hex）。"""
    ukey = canonical_url_key(ann.url or "")
    ckey = canonical_content_key(ann)
    seed = f"u:{ukey}" if ukey else (f"c:{ckey}" if ckey else f"f:{ann.city}|{ann.school_name}|{ann.title}")
    return hashlib.sha256(seed.encode("utf-8", "ignore")).hexdigest()[:16]


def _pick_earliest_ts(t1: str, t2: str) -> str:
    a, b = (t1 or "").strip(), (t2 or "").strip()
    if a and b:
        return min(a, b)
    return a or b


def _pick_latest_ts(t1: str, t2: str) -> str:
    a, b = (t1 or "").strip(), (t2 or "").strip()
    if a and b:
        return max(a, b)
    return a or b


def _ver_tuple(tag: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", str(tag or ""))
    return tuple(int(n) for n in nums) if nums else (0,)


def merge_announcement_pair(base: Announcement, inc: Announcement) -> Announcement:
    """將兩筆判定為同一則公告的紀錄嚴謹合併（CRDT Join-Semilattice：只升不降，保留所有有效欄位、血統與未來欄位）。"""
    # 決定哪一筆當主體（優先單筆 HTML 詳情頁、其次已爬內文、其次高信度分、其次較高 schema_version）
    b_rank = (
        _url_quality_rank(base.url),
        1 if (base.body_fetched and base.body_text) else 0,
        1 if (base.pdf_fetched and base.pdf_text) else 0,
        int(base.confidence_score or 0),
        int(base.schema_version or 1),
        len(base.body_text or ""),
    )
    i_rank = (
        _url_quality_rank(inc.url),
        1 if (inc.body_fetched and inc.body_text) else 0,
        1 if (inc.pdf_fetched and inc.pdf_text) else 0,
        int(inc.confidence_score or 0),
        int(inc.schema_version or 1),
        len(inc.body_text or ""),
    )
    primary, secondary = (base, inc) if b_rank >= i_rank else (inc, base)
    merged = Announcement.from_dict(primary.to_dict())

    # 若次要紀錄是附件檔連結（如 .odt/.pdf），自動收錄進 attachment_urls 而不流失！
    if secondary.url and _url_quality_rank(secondary.url) == 2:
        existing_att_u = {str(x.get("url") or "").strip() for x in (merged.attachment_urls or []) if isinstance(x, dict)}
        if secondary.url not in existing_att_u:
            merged.attachment_urls.append({"name": (secondary.title or "附加檔案")[:100], "url": secondary.url})

    # 合併較佳欄位
    if not merged.school_name and secondary.school_name:
        merged.school_name = secondary.school_name
    if not merged.school_url and secondary.school_url:
        merged.school_url = secondary.school_url
    if not merged.city and secondary.city:
        merged.city = secondary.city
    if not merged.ownership and secondary.ownership:
        merged.ownership = secondary.ownership

    merged.published_date = _prefer_iso_date(merged.published_date, secondary.published_date)

    if len(secondary.body_text or "") > len(merged.body_text or ""):
        merged.body_text = secondary.body_text
        merged.body_fetched = merged.body_fetched or secondary.body_fetched
    if len(secondary.pdf_text or "") > len(merged.pdf_text or ""):
        merged.pdf_text = secondary.pdf_text
        merged.pdf_fetched = merged.pdf_fetched or secondary.pdf_fetched
    if len(secondary.snippet or "") > len(merged.snippet or ""):
        merged.snippet = secondary.snippet

    # 聯集合併列表欄位
    for attr in ("levels", "recruit_types", "semesters", "subjects_matched"):
        cur_l = list(getattr(merged, attr) or [])
        for v in getattr(secondary, attr) or []:
            if v and v not in cur_l:
                cur_l.append(v)
        setattr(merged, attr, cur_l)

    # 合併附件清單（以正規化 URL 去重）
    att_seen = set()
    merged_atts = []
    for item in list(merged.attachment_urls or []) + list(secondary.attachment_urls or []):
        if not isinstance(item, dict) or not item.get("url"):
            continue
        uk = canonical_url_key(str(item["url"])) or str(item["url"]).strip().lower()
        if uk not in att_seen:
            att_seen.add(uk)
            merged_atts.append(item)
    merged.attachment_urls = merged_atts[:8]

    # 合併多來源驗證標記
    src_seen = []
    for s in (
        list(merged.verified_sources or [])
        + list(secondary.verified_sources or [])
        + ([merged.cms_detected] if merged.cms_detected else [])
        + ([secondary.cms_detected] if secondary.cms_detected else [])
    ):
        s_clean = str(s or "").strip()
        if s_clean and s_clean not in src_seen:
            src_seen.append(s_clean)
    merged.verified_sources = src_seen[:6]

    merged.relevance_score = max(float(merged.relevance_score or 0), float(secondary.relevance_score or 0))

    # 單調血統與未來欄位合併（CRDT：保留最早來源與最新升級版本，透傳未知欄位）
    merged.schema_version = max(int(base.schema_version or 1), int(inc.schema_version or 1))
    merged.classifier_version = max(str(base.classifier_version or ""), str(inc.classifier_version or ""))
    merged.first_seen_at = _pick_earliest_ts(base.first_seen_at, inc.first_seen_at)
    merged.last_seen_at = _pick_latest_ts(base.last_seen_at, inc.last_seen_at)

    # origin_version 優先保留最早版本號（方便追溯「自 v5.6 升級」）
    o_cands = [v for v in (base.origin_version, inc.origin_version) if v]
    if o_cands:
        merged.origin_version = min(o_cands, key=_ver_tuple)
    u_cands = [v for v in (base.upgraded_by_version, inc.upgraded_by_version) if v]
    if u_cands:
        merged.upgraded_by_version = max(u_cands, key=_ver_tuple)

    # 單調合併放榜核對已招滿標記（filled > partial > ""）
    _f_rank = {"": 0, "partial": 1, "filled": 2}
    bf = str(getattr(base, "filled_status", "") or "")
    inf = str(getattr(inc, "filled_status", "") or "")
    if _f_rank.get(inf, 0) > _f_rank.get(bf, 0):
        merged.filled_status = inf
        merged.filled_by_title = inc.filled_by_title
        merged.filled_by_url = inc.filled_by_url
        merged.filled_by_date = inc.filled_by_date
    elif _f_rank.get(bf, 0) > 0:
        merged.filled_status = bf
        merged.filled_by_title = base.filled_by_title or inc.filled_by_title
        merged.filled_by_url = base.filled_by_url or inc.filled_by_url
        merged.filled_by_date = base.filled_by_date or inc.filled_by_date
    f_subjs = list(getattr(base, "filled_subjects", None) or [])
    for s in getattr(inc, "filled_subjects", None) or []:
        if s and s not in f_subjs:
            f_subjs.append(s)
    merged.filled_subjects = f_subjs

    # 透傳保留未來版本新增之未知欄位（primary 優先覆蓋同名鍵，絕不遺失）
    merged_extra: Dict[str, object] = {}
    if isinstance(secondary.extra_fields, dict):
        merged_extra.update(secondary.extra_fields)
    if isinstance(primary.extra_fields, dict):
        merged_extra.update(primary.extra_fields)
    merged.extra_fields = merged_extra
    merged.uid = compute_announcement_uid(merged)
    return merged


def strict_deduplicate_announcements(
    anns: List[Announcement],
) -> Tuple[List[Announcement], Dict[str, int]]:
    """
    對公告清單執行嚴謹三鍵去重與品質合併：
      1. 濾除無效空標題紀錄
      2. 以 `uid`、`canonical_url_key`（正規化詳情頁網址）與 `canonical_content_key`（縣市＋標準校名＋語意標題）三向索引碰撞
      3. 任一命中即以 CRDT 單調原則合併為單一高信度紀錄，並回傳 `(deduped_list, stats)`
    """
    records: List[Optional[Announcement]] = []
    by_url: Dict[str, int] = {}
    by_content: Dict[str, int] = {}
    by_uid: Dict[str, int] = {}

    dropped_invalid = 0
    merged_by_url = 0
    merged_by_content = 0

    for ann in anns:
        title_clean = clean_announcement_title(ann.title or "")
        if len(title_clean) < 4:
            dropped_invalid += 1
            continue
        ann.title = title_clean

        ukey = canonical_url_key(ann.url or "")
        ckey = canonical_content_key(ann)
        uid_k = (ann.uid or "").strip() or compute_announcement_uid(ann)
        ann.uid = uid_k

        hit_idx: Optional[int] = None
        if ukey and ukey in by_url:
            hit_idx = by_url[ukey]
            merged_by_url += 1
        elif ckey and ckey in by_content:
            hit_idx = by_content[ckey]
            merged_by_content += 1
        elif uid_k and uid_k in by_uid:
            hit_idx = by_uid[uid_k]
            merged_by_url += 1

        if hit_idx is not None:
            existing = records[hit_idx]
            assert existing is not None
            # 若同時命中兩筆不同索引（例如 URL 指向 A、Content 指向 B），把 B 也併入 A 徹底消重
            other_candidates = []
            for idx_cand in (by_content.get(ckey) if ckey else None, by_uid.get(uid_k) if uid_k else None):
                if idx_cand is not None and idx_cand != hit_idx and idx_cand not in other_candidates:
                    other_candidates.append(idx_cand)

            combined = merge_announcement_pair(existing, ann)
            for other_idx in other_candidates:
                if records[other_idx] is not None:
                    combined = merge_announcement_pair(combined, records[other_idx])  # type: ignore[arg-type]
                    records[other_idx] = None
                    for mapping in (by_url, by_content, by_uid):
                        for k, v in list(mapping.items()):
                            if v == other_idx:
                                mapping[k] = hit_idx
                    merged_by_content += 1

            records[hit_idx] = combined
            new_u = canonical_url_key(combined.url or "")
            new_c = canonical_content_key(combined)
            new_uid = combined.uid or compute_announcement_uid(combined)
            for k in (ukey, new_u):
                if k:
                    by_url[k] = hit_idx
            for k in (ckey, new_c):
                if k:
                    by_content[k] = hit_idx
            for k in (uid_k, new_uid):
                if k:
                    by_uid[k] = hit_idx
        else:
            idx = len(records)
            records.append(ann)
            if ukey:
                by_url[ukey] = idx
            if ckey:
                by_content[ckey] = idx
            if uid_k:
                by_uid[uid_k] = idx

    out = [r for r in records if r is not None]
    stats = {
        "input_count": len(anns),
        "output_count": len(out),
        "dropped_invalid": dropped_invalid,
        "merged_by_url": merged_by_url,
        "merged_by_content": merged_by_content,
        "total_duplicates_removed": len(anns) - len(out) - dropped_invalid,
    }
    return out, stats
