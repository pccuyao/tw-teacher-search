"""台灣教師甄選爬蟲與搜尋器核心資料模型。"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Dict, List, Optional


class CrawlStatus(str, Enum):
    OK = "OK"
    NOT_MODIFIED = "NOT_MODIFIED"
    EMPTY = "EMPTY"
    ROBOTS_DISALLOWED = "ROBOTS_DISALLOWED"
    BLOCKED_WAF_OR_CAPTCHA = "BLOCKED_WAF_OR_CAPTCHA"
    GEO_OR_TIMEOUT = "GEO_OR_TIMEOUT"
    HTTP_ERROR = "HTTP_ERROR"
    NETWORK_ERROR = "NETWORK_ERROR"


@dataclass
class School:
    code: str
    name: str
    ownership: str          # 公立 / 私立
    levels: List[str]       # ["高中", "高職", "國中", "國小", "特教"]
    city: str
    url: str
    alt_urls: List[str] = field(default_factory=list)
    address: str = ""
    phone: str = ""

    def matches_levels(self, target_levels: List[str]) -> bool:
        if not target_levels:
            return True
        return any(lvl in self.levels for lvl in target_levels)

    def matches_city(self, cities: List[str]) -> bool:
        if not cities:
            return True
        norm_city = self.city.replace("台", "臺")
        return any(c.replace("台", "臺") in norm_city for c in cities)

    def matches_ownership(self, ownership: Optional[str]) -> bool:
        if not ownership or ownership in ("全部", "all", "公私立"):
            return True
        return self.ownership == ownership


@dataclass
class Announcement:
    title: str
    url: str
    school_name: str
    school_url: str
    city: str = ""
    levels: List[str] = field(default_factory=list)
    ownership: str = ""
    published_date: str = ""
    source_type: str = "school_cms"   # "school_cms" | "portal"
    cms_detected: str = ""
    snippet: str = ""
    body_text: str = ""               # 爬取公告詳情頁 HTML 取得之內文
    body_fetched: bool = False        # 是否已成功爬取公告網頁內文
    pdf_text: str = ""                # 爬取附加 PDF 簡章取得之純文字內文
    pdf_fetched: bool = False         # 是否已解析附加 PDF 簡章內文
    attachment_urls: List[Dict[str, str]] = field(default_factory=list)  # 附加檔案清單 [{"name": ..., "url": ...}]
    matched_excerpt: str = ""         # 內文或 PDF 命中關鍵字／科別／學期的上下文摘錄
    # 分類器自動標註欄位
    recruit_types: List[str] = field(default_factory=list)
    semesters: List[str] = field(default_factory=list)
    semester_match_mode: str = ""     # "exact" | "year_compatible" | "unmatched"
    subjects_matched: List[str] = field(default_factory=list)
    is_result_notice: bool = False    # 是否為放榜/錄取名單而非招考簡章
    is_kindergarten: bool = False     # 是否為附設幼兒園/幼教專屬公告
    relevance_score: float = 0.0
    # 資料信效度與跨來源驗證指標（v5.0）
    confidence_grade: str = ""        # "A"(高信度 >=80) | "B"(中信度 60~79) | "C"(待核對 <60)
    confidence_score: int = 0         # 0~100 綜合信效度分數
    verified_sources: List[str] = field(default_factory=list)  # 跨來源驗證清單（如 ["校網(RPage)", "新北市教育局電子公告"]）
    freshness_status: str = ""        # "active"(115學年/近半年) | "recent"(114學年/2025) | "archive"(歷史過期)

    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class SearchQuery:
    levels: List[str] = field(default_factory=list)        # 國小, 國中, 高中, 高職, 特教
    recruit_types: List[str] = field(default_factory=list) # 代理, 代課, 兼課, 獨招
    semester: str = ""                                     # 例如 "115-2", "115-1", "115"
    subjects: List[str] = field(default_factory=list)      # 例如 ["表藝", "視藝", "音樂", "數學"]
    cities: List[str] = field(default_factory=list)        # 例如 ["臺北市", "臺南市"]
    ownership: str = "全部"                                # 公立 / 私立 / 全部
    keywords: List[str] = field(default_factory=list)      # 額外自訂關鍵字
    include_results: bool = False                          # 是否包含放榜/錄取名單
    exclude_kindergarten: bool = False                     # 是否排除純附設幼兒園公告
    strict_semester: bool = False                          # True=僅接受明確出現學期編號(如115-2/第二學期)
    search_pdf: bool = False                               # True=手動啟用 PDF 簡章內文檢索（預設關閉，篩選後手動觸發）
    date_from: str = ""                                    # 公告日期起日 (YYYY-MM-DD，含當日)
    date_to: str = ""                                      # 公告日期迄日 (YYYY-MM-DD，含當日)
    only_with_date: bool = False                           # True=僅顯示有明確公告日期之公告
    min_confidence: str = ""                               # ""(不限) | "B"(中高信度 A+B) | "A"(僅高信度 A)
    exclude_archive: bool = False                          # True=排除 2024 以前／113 學年以前之過期歷史公告


@dataclass
class SiteCrawlReport:
    school_code: str
    school_name: str
    url: str
    final_url: str
    status: CrawlStatus
    cms: str = ""
    http_status: Optional[int] = None
    ssl_fallback: bool = False
    announcements_found: int = 0
    elapsed_ms: int = 0
    error: str = ""
    etag: str = ""
    last_modified: str = ""
    content_hash: str = ""
    changed: bool = True
