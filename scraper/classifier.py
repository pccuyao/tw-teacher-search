"""
台灣教師甄選公告分類器、學期正規化引擎、科別同義詞展開與多維度評分公式（v4.1 高精度版）。

支援：
- Unicode NFKC 正規化（自動修正 CJK 相容表意文字如「年度」→「年度」與全形標點）
- 兩段式高精度＋高召回教職招考判定（排除健檢、研習、改敘、課表、學分班、導覽列選單連結等雜訊）
- 級別識別：國小、國中、高中、高職、特教（並獨立標記「附設幼兒園」純幼教公告）
- 甄選類別：代理教師、代課教師（含「代理(課)」「代理(代課)」）、兼課/兼任教師、獨招（正式教師自辦甄選）
- 學期比對：支援 "115-2" 對應 "115學年度第2學期" / 聘期推論 / 上學期 ≤ 9/30、下學期 ≥ 2/28 公告日期原則
- 科別比對：內建藝能科（表藝／視藝／音樂）與國中小領域、高中職群科同義詞表（移除跨科誤配）
- 放榜／錄取結果精準判定（保留「結果暨續辦第N次招考」等仍可報名的複合公告！）
"""

from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from typing import Dict, List, Optional, Tuple

from .models import Announcement, SearchQuery


# ---------------------------------------------------------------------------
# 0. Unicode NFKC 正規化與標題清理
# ---------------------------------------------------------------------------
def normalize_text(text: str) -> str:
    """將 CJK 相容表意文字（如 年度、錄取）與全形數字／括號轉為標準 NFKC 形式。"""
    if not text:
        return ""
    return unicodedata.normalize("NFKC", text)


TITLE_NOISE_SUFFIX_RE = re.compile(
    r"(?:\s*(?:此篇公告包含附件|本篇公告包含附件|內含附件|含附件|置頂|HOT|NEW|\(\d{2,6}\)|\[\d{2,6}\]|\s*更新$))+",
    re.I,
)
TITLE_LEADING_DATE_RE = re.compile(
    r"^(?:[\[\(【]?\s*(?:20\d{2}|1[01]\d)[/\-\.]\d{1,2}[/\-\.]\d{1,2}\s*[\]\)】]?\s*[-:|]?\s*)"
)


def clean_announcement_title(title: str) -> str:
    """清理校網公告標題中常見的 UI 雜訊（如「此篇公告包含附件」、多餘空白、相容異體字）。"""
    t = normalize_text(title)
    t = re.sub(r"\s+", " ", t).strip()
    t = TITLE_NOISE_SUFFIX_RE.sub("", t).strip()
    return t


def canonical_title_key(title: str) -> str:
    """產生用於跨站與跨日期去重的正規化標題指紋（去除前後日期、前綴標籤、空白與標點）。"""
    t = clean_announcement_title(title)
    t = TITLE_LEADING_DATE_RE.sub("", t)
    t = re.sub(r"\s*\(\s*(?:20\d{2}|1[01]\d)[/\-\.]\d{1,2}[/\-\.]\d{1,2}\s*\)\s*$", "", t)
    t = re.sub(r"^(?:重要\s*|置頂\s*|【[^】]{1,12}】|\[[^\]]{1,12}\]|公告\s*[-:：]|轉知\s*[-:：]?|急徵\s*[-:：]?|徵才\s*[-:：]?)+", "", t)
    t = t.replace("台", "臺")
    t = re.sub(r"[\s\-_/\\.,，。、；;：:()\[\]【】「」『』《》〈〉!！?？~～*＊·•]", "", t)
    return t.lower()[:50]


# ---------------------------------------------------------------------------
# 1. 教職類別正規化關鍵字規則（均於 NFKC 正規化後比對）
# ---------------------------------------------------------------------------
RECRUIT_TYPE_PATTERNS: Dict[str, List[str]] = {
    "代理": [
        r"代理教師", r"代理老師", r"代理\s*\(課\)", r"代理\s*\(?代課\)?",
        r"代理暨代課", r"代理[/、及與]代課", r"長期代理", r"短期代理", r"臨時代理",
        r"懸缺代理", r"育嬰.*代理", r"娩假代理", r"產前假代理", r"留職停薪代理",
        r"實缺代理", r"虛缺代理", r"兵缺代理", r"病假代理", r"侍親.*代理",
        r"合理員額.*代理", r"增置.*代理", r"自辦.*代理",
        r"(?:第[一二三四五六七八九十\d]+次|續招).*代理",
        r"(?:國小|國中|高中|高職|特教).*代理",
        r"代理(?:專任)?輔導", r"代理特教", r"代理專輔",
    ],
    "代課": [
        r"代課教師", r"代課老師", r"代理\s*\(課\)", r"代理\s*\(?代課\)?",
        r"鐘點代課", r"鐘點教師", r"鐘點支援教師", r"長期代課", r"短期代課", r"臨時代課",
        r"代理暨代課", r"代理[/、及與]代課", r"課務排代", r"代課人力",
        r"教學支援(?:工作)?人員", r"誠徵.*代課", r"急徵.*代課", r"徵求.*代課",
        r"代課職缺", r"代課",
    ],
    "兼課": [
        r"兼任教師", r"兼任老師", r"兼課教師", r"兼課老師",
        r"兼任[/、]代課", r"兼任\s*\(?代課\)?", r"兼代課",
        r"兼課", r"兼任", r"鐘點兼任", r"外聘師資",
    ],
    "獨招": [
        r"專任教師甄選", r"正式教師甄選", r"正式\(獨招\)",
        r"獨招", r"獨立招生", r"自辦.*(?:專任|正式)教師",
        r"新進(?:正式|專任)?教師甄選", r"專任教師.*(?:簡章|招考|甄試)",
        r"正式教師.*(?:簡章|招考|甄試)", r"聯合甄選.*(?:簡章|缺額|名額)",
    ],
}

# 純導覽列／選單／系統入口連結（不可當作單則招考公告，但爬蟲仍可追蹤其 href 進入子頁）
NAV_MENU_EXACT_RE = re.compile(
    r"^(?:查看更多|檢視更多|看更多|更多|回首頁|前往|進入|連結|點我)?\s*"
    r"(?:教師甄選|教甄|代理教師|代課教師|兼任教師|兼課教師|代理代課教師|代理及代課教師|"
    r"代理教師甄選|代課教師甄選|代理代課教師甄選|自辦代理教師甄選|教師徵才|徵才資訊|教職甄選|"
    r"人事甄選|本縣教師甄選介聘|教師甄選介聘|聯合甄選|代理代課教師媒合)"
    r"(?:專區|系統|報名系統|平台|平臺|網|網站|資訊|公告|公告區|區|一覽表|專頁|入口|名單|簡章|連結|\.{2,3}|…)*$"
)

# 兩段式教師招考判定：必須同時具備「教師角色詞」＋「招考／徵才動作詞」
TEACHER_ROLE_RE = re.compile(
    r"(?:教師|老師|教甄|代理|代課|兼課|兼任|鐘點|科任|導師|教學支援|專輔|巡迴|"
    r"特教(?:師|老師|代理|代課)|雙語(?:師|老師|代理|代課)|儲備教師)"
)
RECRUIT_ACTION_RE = re.compile(
    r"(?:甄選|甄試|招考|教甄|簡章|徵才|徵聘|誠徵|急徵|招聘|徵求|招募|續招|續辦|"
    r"聘任|缺額|職缺|代課人力|儲備教師|自辦|錄取|放榜|榜單|正取|無人報[名考]|待聘|媒合)"
)

# 硬排除：無論是否含「代理教師／專任教師／特教教師」，皆屬非招考之福利／研習／學生招生鑑定／法規／行政雜訊
HARD_EXCLUDE_RE = re.compile(
    r"(?:健康檢查|健檢|補助(?:辦法|申請|費|作業|案|計畫)?|產業工會|教師工會|工會.*研習|"
    r"線上研習|增能研習|教師研習|研習(?:公告|資訊|課程|通知|活動|簡章|計畫)|工作坊|"
    r"種子(?:教師|導師)招募|美感智能閱讀|安妮新聞|線上招募說明會|招募說明會|線上說明會|"
    r"青年生涯領航|外交小尖兵|領航營|教師社群招募|學習扶助組卷|AI智慧小車|"
    r"年資(?:改敘|提敘|採計)|改敘|提敘|緩召|兵役緩召|課表|配課表|行事曆|"
    r"會議(?:紀錄|通知|議程)|校務會議|基本資料表|人才庫(?:登錄|建置|名單|培訓|系統操作)|徵才影片|宣導影片|"
    r"學分班|碩士(?:在職)?專?班|博士班|在職專班|推廣教育|招生簡章|招生鑑定|鑑定安置|鑑定簡章|"
    r"資賦優異學生鑑定|性向資優鑑定|藝術才能班[^。]{0,30}(?:招生|鑑定|術科測驗)|"
    r"甄試入學|甄選入學|免試入學|特色招生|入學招生|入學簡章|升學訊息|新生入學|新生報到|招生訊息|"
    r"襄試(?:教師|人員|委員)|監試(?:教師|人員|委員)|機動評審委員|試務工作[^。]{0,15}委員|教師評審委員會委員|教評會委員|"
    r"人事費|預算|決標|招標|採購|發包|"
    r"觀議課|公開授課|作業要點|修正發布|實施要點|辦法修正|法令宣導|"
    r"敘薪|薪資|考核|考績|差勤|請假規則|退休|撫卹|公保|勞保|健保|"
    r"表揚|優良教師|師鐸獎|教學卓越|研討會|座談會|問卷|調查表|填報|成果報告|經費核銷|"
    r"教案(?:設計|徵選|甄選|徵件|比賽|競賽|評選|徵集)|優良教案|教學設計(?:甄選|徵選|徵件|示例|比賽)|"
    r"徵稿(?:活動|簡章|辦法|啟事)?|新詩徵稿|作品徵件|徵件(?:活動|簡章|辦法)|徵文(?:活動|簡章|辦法)|教學創新行動計畫|"
    r"榮獲[^。]{0,20}(?:佳作|特優|優等|第一名|第二名|第三名|金牌|銀牌|銅牌)|"
    r"學生.*甄選|新生.*甄選|轉學.*簡章|社團.*甄選|獎學金|比賽|競賽|家長會|校慶|運動會|冬令營|夏令營|"
    r"校長(?:候用|甄選|遴選)|主任(?:候用|甄選)|候用校長|候用主任|"
    r"商借教師|徵聘商借|專案商借|商借人員|借調教師|教師借調|商借公立[^。]{0,12}教師|"
    r"教學支援(?:工作)?人員[^。]{0,18}(?:認證|培訓|研習)|"
    r"本土語(?:言)?(?:教學支援)?(?:工作)?人員[^。]{0,18}(?:認證|培訓)|"
    r"(?:認證計畫|認證簡章|資格認證)(?:簡章)?|"
    r"徵才管道宣導|教學檔案[^。]{0,12}甄選|"
    r"課後照顧(?:班|服務人員)|課照班|安親班|育樂營)"
)

# 非教師職缺排除（若標題未同時出現明確教師招募字樣則排除）
NON_TEACHER_STAFF_RE = re.compile(
    r"(?:交通車司機|駕駛員|校安人力|校安人員|學務創新人力|行政助理|行政人力|約僱人員|約用人員|"
    r"約僱技佐|技佐|書記|辦事員|幹事|工友|技工|技士|警衛|保全|廚工|廚師|廚房人員|"
    r"護理師|護理人員|校護|營養師|專任運動教練|運動教練|運動防護員|運動防護人員|"
    r"特教學生助理員|特教助理員|教師助理員|助理員|教保員|社工師|心理師|"
    r"治療師|語言治療|職能治療|物理治療|生活輔導員|宿舍.*輔導|值日夜人員|臨時人員|專案人員|專案助理|"
    r"計畫助理|研究助理|工讀生|志工|清潔人員|人事主任|會計主任|主計|身障特考職務代理)"
)

# 放榜 / 錄取結果 / 考程試場 / 成績查詢 / 審查名冊判定（非開放報名簡章，預設篩選與 Webhook 皆排除）
RESULT_NOTICE_RE = re.compile(
    r"(?:錄取名單|錄取名冊|錄取清冊|錄取公告|錄取人員|錄取結果|正備取名單|報到名單|"
    r"甄選結果|甄試結果|招考結果|結果公告|審查結果|"
    r"第\s*[一二三四五六七八九十\d]+\s*[次階]?(?:招考?|階段)?結果|"
    r"放榜|榜單|正取.*備取|無人報考|無人報名|足額錄取|錄取名單公告|"
    r"成績公告|成績查詢|成績複查|甄選成績|甄試成績|初試成績|複試成績|筆試成績|試教成績|成績通知|"
    r"各科成績結果|成績結果|成績清冊|甄試人員成績|甄選人員成績|"
    r"選擇題正確答案|試題(?:及|與)?答案|試題疑義|試教範圍|筆試範圍|命題範圍|是否(?:辦理)?初[試選]科目|"
    r"複試名單|初試名單|進入複選名單|初審合格名單|合格名單|資格審查名單|參加甄試名單|應試名單|筆試名單|"
    r"參加(?:甄選|甄試)人員名單|甄試名單公告|甄選名單公告|口試名單|試教名單|"
    r"(?:初試|複試|正備取)?備取遞補名單|遞補名單|分發結果名單|分發作業名單|審查(?:作業)?通過名單|"
    r"參加(?:甄選|甄試)?名冊|報名名冊|資格審查名冊|"
    r"應考順序|應試順序|口試順序|試教順序|面試順序|甄選順序|報到順序|順序表|"
    r"試場平面圖|試場配置|試場分配|試場位置(?:圖)?|考場平面圖|考場配置|考場分配|考場位置(?:圖)?|座位表|試場規則|"
    r"(?:應考(?:人員)?|應試(?:人員)?|考生|甄選|甄試|招考|初試|複試|初選|複選|口試|試教|面試|筆試|報到|分發|考場|試場)\s*[】\]）)]*\s*(?:注意事項|須知|位置圖|分布|事項)|"
    r"應考注意事項|應試須知|考生(?:應試)?須知|甄選注意事項|複試注意事項|複選注意事項|報到須知|應試事項|應考事項|甄試事項|"
    r"口試時間表|試教時間表|試教[、及與]?口試時間|"
    r"停止後續(?:招考|甄選))"
)

# 複合續招例外：例如「第2次招考結果暨第3次招考公告」「無人報名，開放第5次報名」仍為有效招考！
ACTIVE_CONTINUATION_RE = re.compile(
    r"(?:暨(?:續辦|續招|辦理|公告第|第\s*[一二三四五六七八九十\d]+\s*[次階])|"
    r"續辦第|續招|開放第.*報名|受理第.*報名|缺額公告|賡續辦理|下次招聘|"
    r"繼續辦理.*(?:招考|甄選)|及第\s*[一二三四五六七八九十\d]+\s*次(?:招考|甄選)?(?:簡章|公告))"
)

# 附設幼兒園純幼教公告識別（不含同時招考國小／國中部者）
KINDERGARTEN_RE = re.compile(r"(?:附設幼兒園|幼兒園|幼教|學前特教|契約進用教保員|教保員)")
NON_KINDER_COMBINED_RE = re.compile(r"(?:國小部|國中部|高中部|暨國小|及國小|國小及幼兒園|國小暨附設幼兒園|國小暨幼兒園)")

# 學校級別識別（用於無校代碼的跨校入口網公告）
LEVEL_TEXT_PATTERNS: Dict[str, re.Pattern] = {
    "國小": re.compile(r"(?:國民小學|國小|小學|實小|附小)"),
    "國中": re.compile(r"(?:國民中學|國中|初級中學|附中國中部)"),
    "高職": re.compile(r"(?:技術型高級中等學校|高職|高工|高商|農工|商工|家商|工農|海事|水產|餐旅|工業職業|商業職業|農業職業|家事職業|醫護)"),
    "高中": re.compile(r"(?:高級中學|高級中等學校|完全中學|高中|女中|實中|附中)"),
    "特教": re.compile(r"(?:特殊教育學校|特殊學校|啟聰|啟明|啟智|特教學校)"),
}

# ---------------------------------------------------------------------------
# 2. 科別 / 領域同義詞展開表（由 scraper/curriculum.py 統一維護十二年國教八大領域＋技高 15 群科）
# ---------------------------------------------------------------------------
from .curriculum import CURRICULUM_GROUPS, SUBJECT_SYNONYMS  # noqa: E402,F401

# 教職類別別名正規化
TYPE_ALIASES: Dict[str, str] = {
    "代理": "代理",
    "代理教師": "代理",
    "代課": "代課",
    "代課教師": "代課",
    "鐘點": "代課",
    "兼課": "兼課",
    "兼任": "兼課",
    "兼課教師": "兼課",
    "兼任教師": "兼課",
    "兼課(兼任)": "兼課",
    "獨招": "獨招",
    "正式": "獨招",
    "專任": "獨招",
    "正式(獨招)": "獨招",
}

LEVEL_ALIASES: Dict[str, str] = {
    "國小": "國小", "小學": "國小", "國民小學": "國小",
    "國中": "國中", "國民中學": "國中",
    "高中": "高中", "高級中學": "高中", "普通高中": "高中",
    "高職": "高職", "職校": "高職", "技術型高中": "高職", "高工": "高職", "高商": "高職",
    "特教": "特教", "特殊教育": "特教",
}


def normalize_recruit_type(t: str) -> str:
    t = normalize_text(t).strip()
    return TYPE_ALIASES.get(t, t)


def normalize_level(lvl: str) -> str:
    lvl = normalize_text(lvl).strip()
    return LEVEL_ALIASES.get(lvl, lvl)


def parse_semester_spec(sem: str) -> Tuple[Optional[int], Optional[int]]:
    """將 '115-2' / '115學年度第2學期' / '115下' / '115' 解析為 (學年, 學期)。"""
    if not sem:
        return None, None
    s = normalize_text(sem).strip().replace("－", "-").replace("—", "-").replace(" ", "")
    m = re.match(r"^(\d{2,3})[-_/]?([12上下])$", s)
    if m:
        yr = int(m.group(1))
        term = 1 if m.group(2) in ("1", "上") else 2
        return yr, term
    m = re.search(r"(\d{2,3})\s*學年度?\s*第?\s*([12一二上下])\s*學?期?", s)
    if m:
        yr = int(m.group(1))
        t_raw = m.group(2)
        term = 1 if t_raw in ("1", "一", "上") else 2
        return yr, term
    m = re.match(r"^(\d{2,3})學?年?度?$", s)
    if m:
        return int(m.group(1)), None
    return None, None


_MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _parse_single_date_str(src: str) -> Optional[Tuple[int, int, int]]:
    """將單一日期字串解析為西元 (year, month, day)，支援西元、民國、RFC-2822 與 7 碼民國戳記。"""
    import datetime as _dt

    if not src:
        return None
    s = normalize_text(src).strip()
    if not s:
        return None

    # 1. RFC-2822 (例: Wed, 08 Jul 2026)
    m_rfc = re.search(r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(20[12]\d)\b", s, re.I)
    if m_rfc:
        d, mo, y = int(m_rfc.group(1)), _MONTH_MAP[m_rfc.group(2).lower()], int(m_rfc.group(3))
        try:
            _dt.date(y, mo, d)
            return y, mo, d
        except ValueError:
            pass

    # 2. 西元 YYYY[-/.年]M[-/.月]D
    m_ad = re.search(r"(20[12]\d)\s*[/\-\.年]\s*(\d{1,2})\s*[/\-\.月]\s*(\d{1,2})", s)
    if m_ad:
        y, mo, d = int(m_ad.group(1)), int(m_ad.group(2)), int(m_ad.group(3))
        try:
            _dt.date(y, mo, d)
            return y, mo, d
        except ValueError:
            pass

    # 3. 民國 YYY[-/.年]M[-/.月]D
    m_roc = re.search(r"(?<!\d)(1\d{2})\s*[/\-\.年]\s*(\d{1,2})\s*[/\-\.月]\s*(\d{1,2})", s)
    if m_roc:
        y, mo, d = int(m_roc.group(1)) + 1911, int(m_roc.group(2)), int(m_roc.group(3))
        try:
            _dt.date(y, mo, d)
            return y, mo, d
        except ValueError:
            pass

    # 4. 7 碼民國日期戳記（例: (1151125) / 1151126）
    m_roc7 = re.search(r"(?<!\d)(11[2-9])(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)", s)
    if m_roc7:
        y, mo, d = int(m_roc7.group(1)) + 1911, int(m_roc7.group(2)), int(m_roc7.group(3))
        try:
            _dt.date(y, mo, d)
            return y, mo, d
        except ValueError:
            pass

    return None


def normalize_published_date(published_date: str = "", title: str = "", body_text: str = "") -> str:
    """
    將公告日期統一正規化為標準可排序 ISO 格式 'YYYY-MM-DD'。
    優先序：
      1. 明確 published_date 欄位
      2. 內文明確「公告／發布／發佈／張貼／刊登日期」或「自 Y年M月D日 起公告」標籤（嚴格排除報名／甄試／考試／截止日期）
      3. 標題首尾日期戳記
    """
    # 1. 原始 published_date 欄位
    parsed = _parse_single_date_str(published_date)
    if parsed:
        return f"{parsed[0]:04d}-{parsed[1]:02d}-{parsed[2]:02d}"

    # 2. 內文明確發佈／公告日期標籤（優先匹配高確信度公告標籤，避免誤抓報名日期／甄試日期／截止日期）
    if body_text:
        nb = normalize_text(body_text[:1200])
        for pat in (
            r"(?:公告日期|發布日期|發佈日期|張貼日期|刊登日期|公告時間|發布時間|發佈時間|更新日期|上稿日期)\s*[:：]\s*([^\s,，。;；]{6,24})",
            r"(?:公告期間|公告時間)\s*[:：]?\s*(?:自\s*)?([^\s,，。;；~～至迄]{6,22})",
            r"自\s*((?:20[12]\d|1\d{2})\s*[/\-\.年]\s*\d{1,2}\s*[/\-\.月]\s*\d{1,2}\s*日?)\s*(?:起\s*(?:至[^。；\n]{0,20})?公告|公告)",
            r"(?:^|[\s｜|【\[(（])日期\s*[:：]\s*([^\s,，。;；]{6,22})",
        ):
            for m in re.finditer(pat, nb):
                parsed = _parse_single_date_str(m.group(1))
                if parsed and 2020 <= parsed[0] <= 2027:
                    return f"{parsed[0]:04d}-{parsed[1]:02d}-{parsed[2]:02d}"

    # 3. 標題首部或尾部括號日期戳記（避免誤抓內文未來聘期如 116/02/01）
    if title:
        nt = normalize_text(title)
        for cand in (nt[:28], nt[-24:]):
            parsed = _parse_single_date_str(cand)
            if parsed and 2023 <= parsed[0] <= 2027:
                return f"{parsed[0]:04d}-{parsed[1]:02d}-{parsed[2]:02d}"

    return ""


def extract_publication_date(published_date: str = "", text: str = "") -> Optional[Tuple[int, int, int]]:
    """
    從公告系統發布日或內文/標題擷取公告發布日期，回傳民國 (roc_year, month, day)。
    支援：2026/08/25、2026-12-10、115/09/15、Wed, 08 Jul 2026、1151125 等格式。
    """
    iso = normalize_published_date(published_date, title=text[:120] if text else "", body_text=text[:600] if text else "")
    if iso:
        y, mo, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
        roc_y = y - 1911
        if 100 <= roc_y <= 150:
            return roc_y, mo, d
    return None


EXAM_DATE_CTX_RE = re.compile(
    r"(?:甄選日期|甄試日期|考試日期|招考日期|報名日期|報名時間|初試日期|複試日期|面試日期|試教日期|"
    r"續辦第[^。；\n]{0,10}招考|辦理第[^。；\n]{0,10}招考)[^。；\n]{0,30}"
)
# 明確「聘期起日」（僅抓『自』後面的起始日，絕不抓『至／迄 7/31』結束日！）
HIRE_START_RE = re.compile(
    r"(?:聘期|聘任期間|聘任起訖|聘任起迄|代理期間|代課期間|兼課期間|起聘日)[^。；\n]{0,18}?"
    r"(?:自|從|:|：)\s*(1\d{2})\s*[/\-\.年]\s*(\d{1,2})\s*[/\-\.月]"
)
# 簡章表格中的起迄區間起日（如 116年2月1日~116年7月31日 或 116.02.1-116.07.31）
HIRE_RANGE_START_RE = re.compile(
    r"(1\d{2})\s*[/\-\.年]\s*(\d{1,2})\s*[/\-\.月]\s*\d{1,2}\s*日?\s*(?:[~～\-－至迄]|起至)\s*"
    r"(1\d{2})\s*[/\-\.年]\s*(\d{1,2})\s*[/\-\.月]"
)


def _extract_exam_dates(nt: str) -> List[Tuple[int, int, int]]:
    """從公告內文／標題擷取明確的考試／招考／報名日期，回傳民國 (roc_y, month, day) 清單。"""
    out: List[Tuple[int, int, int]] = []
    seen = set()
    for m in EXAM_DATE_CTX_RE.finditer(nt):
        parsed = _parse_single_date_str(m.group(0))
        if parsed:
            roc_y = parsed[0] - 1911
            if 100 <= roc_y <= 150:
                tup = (roc_y, parsed[1], parsed[2])
                if tup not in seen:
                    seen.add(tup)
                    out.append(tup)
    # 亦支援「於 115年12月15日 ... 辦理／續辦／招考」
    for m in re.finditer(r"於\s*((?:20[12]\d|1\d{2})\s*[/\-\.年]\s*\d{1,2}\s*[/\-\.月]\s*\d{1,2})[^。；\n]{0,20}(?:辦理|續辦|招考|甄選|考試|報名)", nt):
        parsed = _parse_single_date_str(m.group(1))
        if parsed:
            roc_y = parsed[0] - 1911
            if 100 <= roc_y <= 150:
                tup = (roc_y, parsed[1], parsed[2])
                if tup not in seen:
                    seen.add(tup)
                    out.append(tup)
    return out


def _extract_hire_start_months(nt: str) -> List[Tuple[int, int]]:
    """僅擷取『聘期起日』（民國年, 起聘月），絕不將結束日（如至 116/7/31）誤當起聘日。"""
    starts: List[Tuple[int, int]] = []
    for m in HIRE_START_RE.finditer(nt):
        ry, mo = int(m.group(1)), int(m.group(2))
        if 100 <= ry <= 150 and 1 <= mo <= 12 and (ry, mo) not in starts:
            starts.append((ry, mo))
    for m in HIRE_RANGE_START_RE.finditer(nt):
        ry, mo = int(m.group(1)), int(m.group(2))
        if 100 <= ry <= 150 and 1 <= mo <= 12 and (ry, mo) not in starts:
            starts.append((ry, mo))
    return starts


def infer_semester_by_pub_date(
    event_date: Tuple[int, int, int],
    mentioned_years: List[int],
) -> Optional[str]:
    """
    依台灣教甄實務之「公告日期／考試日期」判定上下學期（避免把第一學期招全學年、聘期至 7/31 誤判為下學期）：
      - 4 月 ～ 9 月（4/1 ~ 9/30）：上學期（第 1 學期 Y-1，含全學年聘至隔年 7/31）
      - 12 月 ～ 隔年 3 月（12/1 ~ 隔年 3/31）：下學期（第 2 學期 Y-2）
      - 10 月 ～ 11 月：學期中補缺，預設上學期 Y-1（除非標題明寫第 2 學期或起聘日明確為隔年 1~3 月）
    """
    roc_y, mo, _day = event_date

    # 12 月公告／考試 -> 當學年下學期 (roc_y-2)，例如 115年12月 -> 115-2
    if mo == 12:
        if not mentioned_years or roc_y in mentioned_years:
            return f"{roc_y}-2"

    # 1 ~ 3 月公告／考試 -> 前一學年下學期 ((roc_y-1)-2)，例如 116年1~3月 -> 115-2
    if 1 <= mo <= 3:
        if not mentioned_years or (roc_y - 1) in mentioned_years:
            return f"{roc_y - 1}-2"

    # 4 ~ 9 月公告／考試 -> 當學年上學期／全學年 (roc_y-1)，例如 115年4~9月 -> 115-1
    if 4 <= mo <= 9:
        if not mentioned_years or roc_y in mentioned_years:
            return f"{roc_y}-1"

    # 10 ~ 11 月公告／考試 -> 學期中補缺，預設當學年上學期 (roc_y-1)
    if 10 <= mo <= 11:
        if not mentioned_years or roc_y in mentioned_years:
            return f"{roc_y}-1"

    return None


def extract_semesters(text: str, published_date: str = "") -> Tuple[List[str], List[int]]:
    """
    從標題、內文、公告發布日期與考試／報名日期精準判定學期（如 '115-2' / '115-1'）：
      1. 標題／內文明確寫出學期（如 115-2、115學年度第2學期、115下）優先採用。
      2. 公告日期與考試／報名日期為核心依據：
         - 12 月 ～ 隔年 3 月 -> 下學期（Y-2）
         - 4 月 ～ 9 月（含 9/30 以前） -> 上學期／全學年（Y-1，即使聘期寫至隔年 7/31 也不誤判為下學期！）
         - 10 月 ～ 11 月 -> 若起聘日明確為隔年 1~3 月（如自 116年2月1日起）判為 Y-2，否則為 Y-1。
      3. 嚴格禁止把「聘期結束日 7/31」當作下學期依據！
    """
    nt = normalize_text(text)
    exact_sems: List[str] = []
    years: List[int] = []

    patterns = [
        r"(1\d{2})\s*[-_]\s*0?([12])(?![0-9\-/\.])",
        r"(1\d{2})\s*學年度?\s*第\s*([12一二])\s*學期",
        r"(1\d{2})\s*學年度?\s*([上下])\s*學期",
        r"(1\d{2})\s*([上下])\s*(?:學期|代理|代課|兼課|兼任)",
        r"(1\d{2})\s*\(\s*([12上下])\s*\)",
    ]
    for pat in patterns:
        for m in re.finditer(pat, nt):
            yr = int(m.group(1))
            t = 1 if m.group(2) in ("1", "一", "上") else 2
            tag = f"{yr}-{t}"
            if tag not in exact_sems:
                exact_sems.append(tag)
            if yr not in years:
                years.append(yr)

    for m in re.finditer(r"(1\d{2})\s*學年度?", nt):
        yr = int(m.group(1))
        if yr not in years:
            years.append(yr)

    pub = extract_publication_date(published_date, nt)
    exam_dates = _extract_exam_dates(nt)
    hire_starts = _extract_hire_start_months(nt)
    has_feb_start = any(1 <= mo <= 3 for _ry, mo in hire_starts)
    has_aug_start = any(7 <= mo <= 9 for _ry, mo in hire_starts)

    # 收集決定性事件日期（考試／招考日期優先於一般公告日，若皆有則一併檢視）
    primary_date = exam_dates[0] if exam_dates else pub
    all_event_dates = exam_dates + ([pub] if pub else [])
    in_dec_to_mar = any((mo == 12 or 1 <= mo <= 3) for _ry, mo, _d in all_event_dates)
    in_apr_to_sep = bool(primary_date and 4 <= primary_date[1] <= 9)

    if not exact_sems:
        if primary_date:
            roc_y, mo, _d = primary_date
            if mo == 12 or 1 <= mo <= 3:
                # 12 ~ 3 月公告／考試 -> 下學期 Y-2
                by_date = infer_semester_by_pub_date(primary_date, years)
                if by_date and by_date not in exact_sems:
                    exact_sems.append(by_date)
            elif 4 <= mo <= 9:
                # 4 ~ 9 月公告／考試 -> 上學期／全學年 Y-1（絕不因聘期至 7/31 誤判下學期）
                by_date = infer_semester_by_pub_date(primary_date, years)
                if by_date and by_date not in exact_sems:
                    exact_sems.append(by_date)
            elif 10 <= mo <= 11:
                # 10 ~ 11 月公告：僅當「聘期起日」明確為隔年 1~3 月且非 8 月起全學年，才判為提前招下學期 Y-2
                if has_feb_start and not has_aug_start:
                    for ry, hmo in hire_starts:
                        if 1 <= hmo <= 3:
                            tag = f"{ry - 1}-2"
                            if tag not in exact_sems:
                                exact_sems.append(tag)
                            break
                else:
                    by_date = infer_semester_by_pub_date(primary_date, years)
                    if by_date and by_date not in exact_sems:
                        exact_sems.append(by_date)
        elif hire_starts:
            # 完全無公告日也無考試日時，僅依「起聘日」推論（絕不看結束日 7/31）
            if has_feb_start and not has_aug_start:
                for ry, hmo in hire_starts:
                    if 1 <= hmo <= 3:
                        tag = f"{ry - 1}-2"
                        if tag not in exact_sems:
                            exact_sems.append(tag)
                        break
            elif has_aug_start:
                for ry, hmo in hire_starts:
                    if 7 <= hmo <= 9:
                        tag = f"{ry}-1"
                        if tag not in exact_sems:
                            exact_sems.append(tag)
                        break
    else:
        # 標題雖沿用「第1學期第N次」，但實際在 11月下旬～3月公告／招考且起聘日明確為隔年 1~3 月（非 8 月起全學年）
        in_late_nov_to_mar = in_dec_to_mar or bool(primary_date and primary_date[1] == 11 and primary_date[2] >= 15)
        if in_late_nov_to_mar and not in_apr_to_sep and has_feb_start and not has_aug_start:
            for ry, hmo in hire_starts:
                if 1 <= hmo <= 3:
                    tag = f"{ry - 1}-2"
                    if tag not in exact_sems:
                        exact_sems.append(tag)
                    break

    for s in exact_sems:
        y_inf = int(s.split("-")[0])
        if y_inf not in years:
            years.append(y_inf)

    if not years and primary_date:
        roc_y, mo, _d = primary_date
        years.append(roc_y if mo >= 4 else roc_y - 1)

    return exact_sems, years


def expand_subject_terms(subject: str) -> List[str]:
    s = normalize_text(subject).strip()
    if not s:
        return []
    if s in SUBJECT_SYNONYMS:
        return list(SUBJECT_SYNONYMS[s])
    terms = [s]
    broad_keys = {"自然", "社會", "普通", "藝術", "藝能科", "綜合活動", "健體", "科技"}
    for key, syns in SUBJECT_SYNONYMS.items():
        if key in broad_keys:
            continue
        if s in syns:
            for syn in syns:
                if syn not in terms:
                    terms.append(syn)
            break
    return terms


def detect_recruit_types(text: str) -> List[str]:
    nt = normalize_text(text)
    found: List[str] = []
    for rtype, pats in RECRUIT_TYPE_PATTERNS.items():
        if any(re.search(p, nt) for p in pats):
            found.append(rtype)
    # 僅在明確屬於高中職／私校正式教師甄選且完全不含代理／代課／兼任字樣時才歸類為獨招
    if (
        not found
        and re.search(r"(?:高級中學|高級中等學校|高中|高職|私立|國立).*(?:教師甄選簡章|教師甄選公告|教師甄試)", nt)
        and not re.search(r"代理|代課|兼任|兼課|鐘點|課後照顧|教學支援", nt)
    ):
        found.append("獨招")
    return found


def detect_is_result_notice(title: str) -> bool:
    """判定公告是否已屬放榜／錄取結果／考程試場／成績查詢／審查名冊（但保留『結果暨續辦第N次招考』或『簡章及報名注意事項』等仍可報名公告）。"""
    nt = normalize_text(title)
    if not RESULT_NOTICE_RE.search(nt):
        return False
    if ACTIVE_CONTINUATION_RE.search(nt):
        return False
    # 若標題本身是「甄選簡章（及注意事項）」，且不含錄取/放榜/成績/名冊/名單/試場/順序表，仍為有效招考簡章
    if "簡章" in nt and not re.search(r"(?:錄取|放榜|榜單|成績|名冊|名單|平面圖|順序表|應考順序|試場|考場|座位表)", nt):
        return False
    return True


def detect_is_kindergarten(title: str) -> bool:
    """判定公告是否僅屬附設幼兒園／幼教專屬公告（不含同時招考國小／國中部者）。"""
    nt = normalize_text(title)
    if not KINDERGARTEN_RE.search(nt):
        return False
    if NON_KINDER_COMBINED_RE.search(nt):
        return False
    return True


def infer_levels_from_text(text: str, school_name: str = "") -> List[str]:
    combined = normalize_text(f"{school_name} {text}")
    found: List[str] = []
    for lvl in ("特教", "高職", "高中", "國中", "國小"):
        if LEVEL_TEXT_PATTERNS[lvl].search(combined):
            if lvl == "高中" and "高職" in found and "高中" not in combined:
                continue
            if lvl not in found:
                found.append(lvl)
    return found


def is_teacher_recruitment_text(text: str, strict_action: bool = True) -> bool:
    """
    高精度＋高召回教師甄選／代理／代課／兼課公告判定：
    - strict_action=True（用於校網首頁／一般公告）：必須同時具備「教師角色」與「招考／徵才動作」，
      且排除純導覽列選單連結、研習／健檢／改敘／課表／學分班等非招考雜訊。
    - strict_action=False（用於新竹市 job、臺南 104、國教署等專用教甄職缺板）：
      允許無動詞的精簡職缺標題（如「高峰國小*115學年度臨時代課教師*」），仍排除非教師與雜訊。
    """
    if not text:
        return False
    nt = clean_announcement_title(text)
    compact = re.sub(r"[\s\-_/\\.,，。、；;：:()\[\]【】「」『』!！?？~～*＊·•]", "", nt)
    if len(compact) < 7:
        return False
    if NAV_MENU_EXACT_RE.match(nt):
        return False
    if HARD_EXCLUDE_RE.search(nt) or HARD_EXCLUDE_RE.search(re.sub(r"\s+", "", nt)):
        return False

    explicit_teacher = bool(
        re.search(
            r"(?:代理教師|代課教師|代課老師|代理老師|兼任教師|兼課教師|鐘點教師|專任教師|正式教師|"
            r"代理\s*\(?代?課\)?|代理暨代課|代理[/、及與]代課|教學支援(?:工作)?人員|專任輔導教師|代理專輔|特教教師)",
            nt,
        )
    )
    if NON_TEACHER_STAFF_RE.search(nt) and not explicit_teacher:
        return False
    # 排除行政／公務人員「職務代理人」（無明確教師角色詞者）
    if "職務代理" in nt and not explicit_teacher:
        return False

    if not TEACHER_ROLE_RE.search(nt):
        return False

    if strict_action:
        if not RECRUIT_ACTION_RE.search(nt):
            return False
    else:
        # 專用教甄板：若連教師/代理/代課/兼任都沒寫則不收
        if not (explicit_teacher or RECRUIT_ACTION_RE.search(nt)):
            return False

    return True


def compute_freshness_status(
    published_date: str,
    semesters: List[str],
    title: str = "",
    ref_date: Optional[_dt.date] = None,
) -> str:
    """
    動態計算公告時效分層（自動隨年度與台灣學制演進，支援 115 → 116 → 117... 跨學年自洽）：
    台灣學年度定義：每年 8/1 起進入新學年度（ROC 年 = 西元年 - 1911；1~7 月屬西元年 - 1912 學年）。
    - "active" （現行）：近 210 天內或當學年／下一學年度（cur_ay, cur_ay+1）
    - "recent" （近期）：前一學年度（cur_ay-1）或近 211~450 天內
    - "archive"（歷史封存）：更早學年度（<= cur_ay-2）或超過 450 天之歷史公告（完整保留不刪除）
    """
    today = ref_date or _dt.date.today()
    cur_ay = (today.year - 1911) if today.month >= 8 else (today.year - 1912)
    active_ays = {cur_ay, cur_ay + 1}
    recent_ays = {cur_ay - 1}

    d = (published_date or "").strip()
    sem_str = " ".join(semesters or [])
    t = normalize_text(title or "")
    mentioned_ays = {
        int(m)
        for m in re.findall(r"\b(1[0-4]\d)(?:-|\s*學年)", f"{sem_str} {t}")
    }

    has_active_sem = bool(mentioned_ays & active_ays)
    has_recent_sem = bool(mentioned_ays & recent_ays)
    has_old_sem = bool(mentioned_ays) and max(mentioned_ays) <= (cur_ay - 2)

    if re.match(r"^\d{4}-\d{2}-\d{2}$", d):
        try:
            pub_dt = _dt.date.fromisoformat(d)
            age_days = (today - pub_dt).days
            if has_old_sem and not has_active_sem and age_days > 180:
                return "archive"
            if age_days <= 210 or pub_dt.year >= today.year:
                return "active"
            if has_active_sem and age_days <= 365:
                return "active"
            if age_days <= 450 or (has_recent_sem and age_days <= 600):
                return "recent"
            return "archive"
        except ValueError:
            pass

    if has_active_sem:
        return "active"
    if has_recent_sem:
        return "recent"
    if has_old_sem:
        return "archive"
    return "recent"


_SHARED_LIST_URL_RE = re.compile(
    r"(?:"
    r"hr\.k12ea\.gov\.tw/(?:ptst|ssta)/jobvacancy(?:/index)?(?:\?page=\d+)?$|"
    r"104\.tn\.edu\.tw/jlist\.aspx$|"
    r"personnel\.k12ea\.gov\.tw/tsn/(?:index/jobtshow\.aspx\?f=[^&]+)?$|"
    r"esa\.ntpc\.edu\.tw/module/elec-bulletin/module/elec-bulletin/ap/newsp$"
    r")",
    re.I,
)


def _is_shared_list_url(url: str) -> bool:
    """判斷網址是否僅指向多筆職缺共用的列表頁（非單筆公告詳情頁）。"""
    if not url:
        return True
    u = url.strip().rstrip("/")
    return bool(_SHARED_LIST_URL_RE.search(u))


# 領域括號消歧：當公告寫「綜合活動領域(童軍教育)」「健康與體育領域(健康教育)」「自然與生活科技領域(生物)」等格式時，
# 先剝除緊接於括號前的「上位領域名」，避免上位領域詞干擾同領域內其他單科比對
_DOMAIN_BEFORE_PAREN_RE = re.compile(
    r"(?:"
    r"綜合活動|健康與體育|健體|自然與生活科技|自然科學|社會|科技|藝術與人文|藝術|語文|數學|生活"
    r")(?:領域)?(?=\s*[（(])"
)

# 行政處室／系統導覽／非招考科別之固定慣用語（比對科別前先剔除，防止誤中輔導／資訊／地理／健康／體育／歷史／自然）
_NON_SUBJECT_NOISE_RE = re.compile(
    r"(?:"
    r"輔導室|輔導處|輔導組|輔導團|課後輔導|課業輔導|學習輔導|生活輔導|補救教學輔導|"
    r"資訊組|資訊群組|資訊網|資訊公開|資訊安全|資訊中心|網站資訊|最新資訊|聯絡資訊|報名資訊|相關資訊|本站資訊|行政資訊|教育資訊|"
    r"地理位置|地理環境|交通位置|"
    r"體育組|體育館|體育場|"
    r"健康中心|健康教育中心|健康聲明|健康檢查|健康管理|身心健康|心理健康|"
    r"物理治療(?:師)?|"
    r"歷史沿革|歷史紀錄|瀏覽歷史|歷史博物館|"
    r"自然人憑證|大自然|"
    r"美術館|音樂廳|音樂會|音樂節|音樂劇|音樂比賽|音樂競賽|管樂團|管樂隊|國樂團|弦樂團|藝起進\s*劇場|"
    r"(?:音樂|美術|表藝|表演藝術|視聽|理化|生物|電腦|資訊|家政|生活科技|專科)教室|"
    r"公民營(?:機構|企業|事業)?|現代公民|數位公民|世界公民|公民素養|好公民"
    r")"
)


def _prepare_text_for_subject_match(text: str) -> str:
    """
    科別比對前預處理：
    1. 領域括號消歧（例如 `綜合活動領域(童軍教育)` → `(童軍教育)`、`健康與體育領域(健康教育)` → `(健康教育)`）
    2. 剔除行政處室與系統版面詞彙（例如 `輔導室`、`資訊群組`、`地理位置`、`健康中心`、`體育組`）
    """
    if not text:
        return ""
    s = _DOMAIN_BEFORE_PAREN_RE.sub("", text)
    s = _NON_SUBJECT_NOISE_RE.sub(" ", s)
    return s


def compute_confidence(ann: Announcement) -> Tuple[int, str]:
    """
    計算單則公告的綜合信效度分數（0~100）與等級（A/B/C）：
    - 官方校網／縣市平台權威基礎 (+25)
    - 學校歸屬完整（已對應教育部 3,901 校名錄：校名＋縣市＋級別） (+15)
    - 具備正規化 ISO 公告日期 (YYYY-MM-DD) (+15)
    - 具備真實單筆詳情頁連結 (+10) 或直連官方簡章檔 (+5)；僅有共用列表頁 (+0)
    - 已擷取真實詳情頁內文或 PDF 簡章 (+15)，另具官方簡章附件清單 (+5)
    - 明確辨識教職類別與學期 (+10)
    - 跨來源雙重以上驗證（例如縣市平台＋校網皆證實） (+10)
    - 歷史過期公告扣分 (-15)、同時缺日期與內文扣分 (-10)
    """
    score = 25 if ann.source_type in ("school_cms", "portal") else 15

    if ann.school_name and ann.city and ann.levels:
        score += 15
    elif ann.school_name or ann.city:
        score += 8

    has_iso_date = bool(re.match(r"^\d{4}-\d{2}-\d{2}$", str(ann.published_date or "")))
    if has_iso_date:
        score += 15

    u_low = (ann.url or "").lower().split("?")[0]
    is_file = any(u_low.endswith(ext) for ext in (".pdf", ".doc", ".docx", ".odt", ".zip"))
    is_shared_list = _is_shared_list_url(ann.url or "")
    if ann.url and ann.url.lower().startswith(("http://", "https://")) and not is_shared_list:
        score += 5 if is_file else 10

    body_s = (ann.body_text or "").strip()
    snip_s = (ann.snippet or "").strip()
    has_real_html_body = bool(body_s) and bool(ann.body_fetched) and (not is_shared_list or body_s != snip_s)
    has_pdf_body = bool((ann.pdf_text or "").strip())
    has_body = has_real_html_body or has_pdf_body
    if has_body:
        score += 15
    if ann.attachment_urls:
        score += 5

    if ann.recruit_types:
        score += 6
    if ann.semesters:
        score += 4

    if len(ann.verified_sources or []) >= 2:
        score += 10

    if ann.freshness_status == "archive":
        score -= 15
    if not has_iso_date and not has_body:
        score -= 10

    score = max(0, min(100, int(score)))
    if score >= 80:
        grade = "A"
    elif score >= 60:
        grade = "B"
    else:
        grade = "C"
    return score, grade


def _extract_excerpt(body: str, terms: List[str], radius: int = 55) -> str:
    """從爬取的公告內文中抽取命中關鍵字前後的精華摘錄。"""
    if not body:
        return ""
    nb = normalize_text(body)
    low = nb.lower()
    for term in terms:
        if not term:
            continue
        nterm = normalize_text(term).lower()
        pos = low.find(nterm)
        if pos != -1:
            start = max(0, pos - radius)
            end = min(len(nb), pos + len(nterm) + radius)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(nb) else ""
            return f"{prefix}{nb[start:end].strip()}{suffix}"
    return nb[:140].strip() + ("…" if len(nb) > 140 else "")


def classify_and_score(ann: Announcement, query: SearchQuery) -> Tuple[bool, Announcement]:
    """
    對單則公告（含標題、摘要、詳情頁 HTML 內文，及當 query.search_pdf=True 時納入 PDF 簡章內文）進行多維度分類、信效度評級與評分：
      Score = w_type * M_type + w_sem * M_sem + w_subj * M_subj + w_kw * M_kw - P_result
    回傳 (是否符合查詢條件, 更新後的 Announcement)。
    """
    ann.title = clean_announcement_title(ann.title)
    body_for_search = ann.body_text or ""
    pdf_for_search = ann.pdf_text or ""
    # 向下相容舊資料若仍把【簡章PDF內文】混在 body_text 中：先拆分，確保 search_pdf=False 時不誤搜 PDF
    if "【簡章PDF內文】" in body_for_search:
        head, tail = body_for_search.split("【簡章PDF內文】", 1)
        body_for_search = head.strip()
        if not pdf_for_search:
            pdf_for_search = tail.strip()

    # 統一正規化公告日期為 YYYY-MM-DD（支援西元、民國、RSS RFC-2822 與內文發布日標籤）
    norm_date = normalize_published_date(ann.published_date, ann.title, body_for_search)
    if norm_date:
        ann.published_date = norm_date

    # 公告日期篩選（含起日／迄日／僅限有標註日期）
    d_from = normalize_published_date(query.date_from) if query.date_from else ""
    d_to = normalize_published_date(query.date_to) if query.date_to else ""
    if query.only_with_date or d_from or d_to:
        if not ann.published_date:
            return False, ann
        if d_from and ann.published_date < d_from:
            return False, ann
        if d_to and ann.published_date > d_to:
            return False, ann

    attach_names = " ".join(
        str(x.get("name") or "") for x in (ann.attachment_urls or []) if isinstance(x, dict)
    )
    active_pdf = pdf_for_search if query.search_pdf else ""
    full_text = normalize_text(
        f"{ann.school_name} {ann.title} {ann.snippet} {body_for_search} {attach_names} {active_pdf}"
    )

    # 1. 補齊級別
    if not ann.levels:
        ann.levels = infer_levels_from_text(f"{ann.title} {body_for_search[:400]}", ann.school_name)

    # 2. 放榜/錄取名單標記（僅依標題判定，並保留「結果暨續辦第N次招考」）
    ann.is_result_notice = detect_is_result_notice(ann.title)
    if ann.is_result_notice and not query.include_results:
        return False, ann

    # 2b. 附設幼兒園純幼教公告標記
    ann.is_kindergarten = detect_is_kindergarten(ann.title)
    if ann.is_kindergarten and query.exclude_kindergarten:
        return False, ann

    # 3. 級別篩選
    target_levels = [normalize_level(x) for x in query.levels if x]
    if target_levels:
        if ann.levels and not any(lvl in ann.levels for lvl in target_levels):
            return False, ann
        if not ann.levels:
            return False, ann

    # 4. 縣市篩選
    if query.cities:
        norm_city = normalize_text(ann.city or ann.school_name or ann.title).replace("台", "臺")
        if not any(c.replace("台", "臺") in norm_city for c in query.cities):
            return False, ann

    # 5. 公私立篩選
    if query.ownership and query.ownership not in ("全部", "all", "公私立"):
        if ann.ownership and ann.ownership != query.ownership:
            return False, ann

    # 6. 教職類別比對（跨標題＋內文；優先重新偵測並保留原平台明標類別）
    detected_types = detect_recruit_types(full_text)
    if ann.recruit_types:
        for t in ann.recruit_types:
            nt = normalize_recruit_type(t)
            if nt == "獨招" and detected_types and "獨招" not in detected_types:
                continue
            if nt not in detected_types:
                detected_types.append(nt)
    ann.recruit_types = detected_types

    target_types = [normalize_recruit_type(x) for x in query.recruit_types if x]
    type_score = 0.0
    if target_types:
        matched_types = [t for t in target_types if t in ann.recruit_types]
        if not matched_types:
            return False, ann
        type_score = 30.0 + 5.0 * min(len(matched_types), 2)
    else:
        type_score = 20.0 if ann.recruit_types else 5.0

    # 7. 學期正規化與比對（跨標題＋內文，如 115-2）
    exact_sems, years = extract_semesters(full_text, ann.published_date)
    ann.semesters = exact_sems or [f"{y}學年" for y in years]

    # 7b. 時效分級與信效度評級計算（v5.1）
    ann.freshness_status = compute_freshness_status(ann.published_date, ann.semesters, ann.title)
    if not ann.verified_sources:
        src_lbl = ann.cms_detected or ("官方平台" if ann.source_type == "portal" else "學校官網")
        ann.verified_sources = [src_lbl]
    ann.confidence_score, ann.confidence_grade = compute_confidence(ann)

    ftier = (query.freshness_tier or "").strip().lower()
    if ftier == "current":
        if ann.freshness_status == "archive":
            return False, ann
    elif ftier in ("active", "recent", "archive"):
        if ann.freshness_status != ftier:
            return False, ann
    elif query.exclude_archive and ann.freshness_status == "archive":
        return False, ann
    min_c = (query.min_confidence or "").strip().upper()
    if min_c == "A" and ann.confidence_grade != "A":
        return False, ann
    if min_c == "B" and ann.confidence_grade not in ("A", "B"):
        return False, ann
    if getattr(query, "exclude_filled", False) and getattr(ann, "filled_status", "") == "filled":
        return False, ann

    sem_score = 0.0
    if query.semester:
        q_yr, q_term = parse_semester_spec(query.semester)
        if q_yr is not None:
            q_tag = f"{q_yr}-{q_term}" if q_term else None
            if q_tag and q_tag in exact_sems:
                ann.semester_match_mode = "exact"
                sem_score = 35.0
            elif q_tag and any(s.startswith(f"{q_yr}-") and s != q_tag for s in exact_sems):
                ann.semester_match_mode = "unmatched"
                return False, ann
            elif (not query.strict_semester) and (q_yr in years) and not exact_sems:
                ann.semester_match_mode = "year_compatible"
                sem_score = 20.0
            elif q_term is None and (q_yr in years or any(s.startswith(f"{q_yr}-") for s in exact_sems)):
                ann.semester_match_mode = "exact"
                sem_score = 30.0
            else:
                ann.semester_match_mode = "unmatched"
                return False, ann
        else:
            if normalize_text(query.semester) in full_text:
                ann.semester_match_mode = "exact"
                sem_score = 25.0
            else:
                return False, ann
    else:
        sem_score = 10.0

    # 8. 科別同義詞比對（先經領域括號消歧與處室版面字剔除，杜絕「綜合活動領域(童軍教育)」誤命中「輔導」等跨科誤配）
    subj_score = 0.0
    matched_terms_for_excerpt: List[str] = []
    if query.subjects:
        matched_subjs: List[str] = []
        subj_search_text = _prepare_text_for_subject_match(full_text).lower()
        for subj in query.subjects:
            terms = expand_subject_terms(subj)
            hit_term = next((term for term in terms if normalize_text(term).lower() in subj_search_text), None)
            if hit_term:
                matched_subjs.append(subj)
                matched_terms_for_excerpt.append(hit_term)
        if not matched_subjs:
            return False, ann
        ann.subjects_matched = matched_subjs
        subj_score = 30.0 + 5.0 * min(len(matched_subjs), 3)
    else:
        subj_score = 10.0

    # 9. 額外關鍵字比對
    kw_score = 0.0
    if query.keywords:
        full_low = full_text.lower()
        if not all(normalize_text(kw).lower() in full_low for kw in query.keywords):
            return False, ann
        matched_terms_for_excerpt.extend(query.keywords)
        kw_score = 15.0

    # 10. 抽取最相關的內文／PDF 命中摘錄供網頁顯示
    excerpt_terms = matched_terms_for_excerpt + ([query.semester] if query.semester else []) + target_types
    pdf_hit = False
    if query.search_pdf and active_pdf and matched_terms_for_excerpt:
        pdf_low = _prepare_text_for_subject_match(normalize_text(active_pdf)).lower()
        if any(normalize_text(t).lower() in pdf_low for t in matched_terms_for_excerpt):
            ann.matched_excerpt = "【PDF內文命中】" + _extract_excerpt(active_pdf, matched_terms_for_excerpt)
            pdf_hit = True
    if not pdf_hit:
        if body_for_search:
            ann.matched_excerpt = _extract_excerpt(body_for_search, excerpt_terms)
        elif query.search_pdf and active_pdf:
            ann.matched_excerpt = "【PDF內文】" + _extract_excerpt(active_pdf, excerpt_terms)
        else:
            ann.matched_excerpt = ""

    # 11. 綜合分數計算（放榜扣分、有抓到內文／PDF 且精確命中加分、高信度與跨來源驗證加權）
    penalty = 15.0 if ann.is_result_notice else 0.0
    if ann.freshness_status == "archive":
        penalty += 10.0
    body_bonus = 5.0 if ((ann.body_fetched or (query.search_pdf and ann.pdf_fetched)) and matched_terms_for_excerpt) else 0.0
    trust_bonus = 5.0 if ann.confidence_grade == "A" else (2.0 if ann.confidence_grade == "B" else 0.0)
    ann.relevance_score = round(max(0.0, type_score + sem_score + subj_score + kw_score + body_bonus + trust_bonus - penalty), 2)
    return True, ann


# ---------------------------------------------------------------------------
# 12. 放榜／錄取公告與招考簡章交叉核對引擎（自動標記「已招滿／部分已招滿」，v5.23）
# ---------------------------------------------------------------------------
ADMISSION_RESULT_RE = re.compile(
    r"(?:錄取名單|錄取名冊|錄取清冊|錄取公告|錄取人員|錄取結果|正備取名單|報到名單|"
    r"正取(?:及|與)?備取(?:人員)?名單|甄選結果|甄試結果|招考結果|結果公告|放榜|榜單|"
    r"足額錄取|停止後續(?:招考|甄選))"
)
FULL_CLOSE_RE = re.compile(r"(?:足額錄取|停止後續(?:招考|甄選)|已全數錄取|已招滿|全額錄取)")
UNFILLED_SIGNAL_RE = re.compile(
    r"(?:無人(?:員)?報[名考]|無人(?:員)?應試|無人(?:員)?錄取|均從缺|全部從缺|皆從缺|從缺|未達錄取標準|無人達錄取標準|"
    r"尚有缺額|續辦第|續招|進行第\s*[一二三四五六七八九十\d]+\s*[招次階]|開放第\s*[一二三四五六七八九十\d]+\s*[招次階]|"
    r"繼續辦理)"
)
ADMIT_CONFIRM_RE = re.compile(
    r"(?:足額錄取|停止後續(?:招考|甄選)|正取\s*(?!從缺|無人|無\b)[：:1-9一二三四五六七八九\u4e00-\u9fff]|"
    r"正取\s*\d+\s*名|錄取\s*[1-9一二三四五六七八九]\s*名|錄取名單如下)"
)
_ROUND_NO_RE = re.compile(r"第\s*([一二三四五六七八九十\d]{1,3})\s*次(?!公告)")
_CN_NUM_MAP = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_BROAD_SUBJ_KEYS = {
    "自然", "社會", "普通", "藝術", "藝能科", "綜合活動", "健體", "科技", "本土語",
    "國語", "英語", "視覺藝術", "美術", "表演藝術", "資訊科技", "資訊科", "動力機械", "設計", "餐飲", "海事", "農藝",
}
_CONCRETE_SUBJECT_KEYS: List[str] = [
    k for k in SUBJECT_SYNONYMS.keys()
    if k not in _BROAD_SUBJ_KEYS and not k.endswith("群")
]


def _parse_cn_or_digit_int(raw: str) -> Optional[int]:
    s = normalize_text(raw or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if "十" in s:
        parts = s.split("十", 1)
        tens = _CN_NUM_MAP.get(parts[0], 1) if parts[0] else 1
        ones = _CN_NUM_MAP.get(parts[1], 0) if parts[1] else 0
        return tens * 10 + ones
    return _CN_NUM_MAP.get(s)


def _extract_round_no(title: str) -> Optional[int]:
    m = _ROUND_NO_RE.search(normalize_text(title or ""))
    return _parse_cn_or_digit_int(m.group(1)) if m else None


def _norm_school_match_key(city: str, school_name: str) -> str:
    c = normalize_text(city or "").replace("台", "臺").strip()
    s = normalize_text(school_name or "").replace("台", "臺").strip()
    if not s or s in ("(詳公告)", "未知學校"):
        return ""
    s = re.sub(r"\s+", "", s)
    s = s.replace("國民中小學", "國中小").replace("國民中學", "國中").replace("國民小學", "國小")
    s = s.replace("高級中等學校", "高中").replace("高級中學", "高中")
    s = re.sub(r"^(?:[\u4e00-\u9fff]{2,3}[縣市])?(?:[\u4e00-\u9fff]{1,4}[區鄉鎮市])?(?:國立|市立|縣立|私立|財團法人|立)+", "", s)
    return f"{c}|{s.lower()}" if s else ""


def _extract_concrete_subjects(text: str) -> List[str]:
    if not text:
        return []
    prepared = _prepare_text_for_subject_match(normalize_text(text)).lower()
    found: List[str] = []
    for key in _CONCRETE_SUBJECT_KEYS:
        syns = SUBJECT_SYNONYMS.get(key) or [key]
        if any(normalize_text(term).lower() in prepared for term in syns):
            found.append(key)
    return found


def _sem_year_sets(sems: List[str], title: str, pub_date: str) -> Tuple[set, set]:
    exact = {s for s in (sems or []) if re.match(r"^\d{2,3}-[12]$", str(s or ""))}
    years = {int(s.split("-")[0]) for s in exact}
    for s in (sems or []):
        m = re.match(r"^(\d{2,3})", str(s or ""))
        if m:
            years.add(int(m.group(1)))
    for m in re.findall(r"(1[01]\d)\s*學?年", normalize_text(title or "")):
        years.add(int(m))
    if not years and re.match(r"^\d{4}-\d{2}-\d{2}$", pub_date or ""):
        y = int(pub_date[:4]) - 1911
        mo = int(pub_date[5:7])
        years.add(y if mo >= 4 else y - 1)
    return exact, years


def _parse_iso_date_safe(d: str) -> Optional[_dt.date]:
    if not d or not re.match(r"^\d{4}-\d{2}-\d{2}$", d.strip()):
        return None
    try:
        return _dt.date.fromisoformat(d.strip())
    except ValueError:
        return None


def _sem_compatible(v_exact: set, v_years: set, r_exact: set, r_years: set) -> bool:
    if v_exact and r_exact:
        return bool(v_exact & r_exact)
    if v_years and r_years:
        return bool(v_years & r_years)
    return False


def _types_compatible(v_types: List[str], r_types: List[str]) -> bool:
    vt = {t for t in (v_types or []) if t}
    rt = {t for t in (r_types or []) if t}
    if vt and rt:
        return bool(vt & rt)
    return True


def reconcile_filled_vacancies(anns: List[Announcement]) -> Dict[str, int]:
    """
    將已抓到的「放榜／錄取名單／甄選結果」公告與同校先前發布的招考公告交叉核對，
    自動為已補滿缺額的招考公告加上 `filled_status`（"filled" / "partial"）、
    `filled_subjects` 及對應放榜公告資訊（`filled_by_title` / `filled_by_url` / `filled_by_date`）。
    嚴格排除「無人報名／從缺／僅試場順序表／僅成績查詢」等非錄取公告，避免誤標已招滿。
    """
    # 1. 重置待重算狀態（確保冪等，若後來出現續招公告可正確更新）
    for a in anns:
        a.filled_status = ""
        a.filled_subjects = []
        a.filled_by_title = ""
        a.filled_by_url = ""
        a.filled_by_date = ""

    # 2. 按學校分組蒐集「確認放榜錄取」與「無人報名／續招」事件
    confirmed_by_school: Dict[str, List[Dict]] = {}
    unfilled_by_school: Dict[str, List[Dict]] = {}

    for a in anns:
        skey = _norm_school_match_key(a.city, a.school_name)
        if not skey:
            continue
        title = clean_announcement_title(a.title or "")
        body = normalize_text(f"{a.snippet or ''}\n{(a.body_text or '')[:1500]}")
        dt_obj = _parse_iso_date_safe(a.published_date)
        exact_s, yrs = _sem_year_sets(a.semesters, title, a.published_date)
        rno = _extract_round_no(title)

        # 記錄「無人報名／從缺／續招」事件，用以避免過早放榜誤標後續仍在續招之缺額
        if UNFILLED_SIGNAL_RE.search(title):
            unfilled_by_school.setdefault(skey, []).append({
                "date": dt_obj,
                "exact": exact_s,
                "years": yrs,
                "types": list(a.recruit_types or []),
                "round": rno,
                "subjects": set(_extract_concrete_subjects(title)),
            })

        if not a.is_result_notice:
            continue
        if not ADMISSION_RESULT_RE.search(title):
            continue

        is_full_close = bool(FULL_CLOSE_RE.search(title) or FULL_CLOSE_RE.search(body))
        title_unfilled = bool(UNFILLED_SIGNAL_RE.search(title))
        body_unfilled = bool(UNFILLED_SIGNAL_RE.search(body))
        body_admit = bool(ADMIT_CONFIRM_RE.search(title) or ADMIT_CONFIRM_RE.search(body))

        # 逐句解析內文，區分各科別為「正取錄取」或「從缺／無人報名」
        admitted_subjs: set = set()
        unfilled_subjs: set = set()
        for clause in re.split(r"[\n。；;]+", f"{title}\n{body}"):
            c = clause.strip()
            if not c:
                continue
            c_subjs = _extract_concrete_subjects(c)
            if not c_subjs:
                continue
            c_unf = bool(UNFILLED_SIGNAL_RE.search(c))
            c_adm = bool(ADMIT_CONFIRM_RE.search(c)) or (
                bool(ADMISSION_RESULT_RE.search(c)) and not c_unf
            )
            if c_unf and not c_adm:
                unfilled_subjs.update(c_subjs)
            elif c_adm and not c_unf:
                admitted_subjs.update(c_subjs)

        if not admitted_subjs and not title_unfilled and not body_unfilled:
            admitted_subjs.update(_extract_concrete_subjects(title))

        # 若標題或內文僅表示無人報名／從缺，且未確認任何正取錄取，絕不標記為已招滿
        if (title_unfilled or body_unfilled) and not admitted_subjs and not body_admit and not is_full_close:
            continue
        if title_unfilled and not admitted_subjs and not is_full_close:
            continue

        confirmed_by_school.setdefault(skey, []).append({
            "ann": a,
            "title": title,
            "url": a.url or "",
            "date_str": a.published_date or "",
            "date": dt_obj,
            "exact": exact_s,
            "years": yrs,
            "types": list(a.recruit_types or []),
            "round": rno,
            "is_kinder": bool(a.is_kindergarten),
            "is_tsw": "教學支援" in title,
            "admitted_subjs": admitted_subjs,
            "unfilled_subjs": unfilled_subjs,
            "is_full_close": is_full_close,
            "body_admit": body_admit,
        })

    # 3. 逐一核對非放榜招考公告
    filled_count = 0
    partial_count = 0

    for v in anns:
        if v.is_result_notice:
            continue
        skey = _norm_school_match_key(v.city, v.school_name)
        cands = confirmed_by_school.get(skey)
        if not cands:
            continue

        v_title = clean_announcement_title(v.title or "")
        v_dt = _parse_iso_date_safe(v.published_date)
        v_exact, v_years = _sem_year_sets(v.semesters, v_title, v.published_date)
        v_round = _extract_round_no(v_title)
        v_is_kinder = bool(v.is_kindergarten)
        v_is_tsw = "教學支援" in v_title
        v_subjs = set(_extract_concrete_subjects(f"{v_title} {v.snippet or ''}"))
        unfilled_evts = unfilled_by_school.get(skey) or []

        best_match: Optional[Tuple[int, str, List[str], Dict]] = None

        for r in cands:
            if r["ann"] is v or (r["url"] and v.url and r["url"] == v.url):
                continue
            if v_is_kinder != r["is_kinder"]:
                continue
            if v_is_tsw != r["is_tsw"]:
                continue
            if not _sem_compatible(v_exact, v_years, r["exact"], r["years"]):
                continue
            if not _types_compatible(v.recruit_types, r["types"]):
                continue

            # 若雙方皆有「第N次」則必須一致
            if v_round is not None and r["round"] is not None and v_round != r["round"]:
                continue

            # 時間順序核對：放榜日須 >= 招考公告日（容許跨站同步 -1 天，上限 120 天）
            day_diff: Optional[int] = None
            if v_dt and r["date"]:
                day_diff = (r["date"] - v_dt).days
                if day_diff < -1 or day_diff > 120:
                    continue
            elif v_round is None and not (v_subjs and r["admitted_subjs"]):
                continue

            # 若該放榜日之後（或未明列正取時之同日）還有同校、同次別／同科別的「無人報名／續招」事件，代表尚未招滿
            superseded_by_reopen = False
            if r["date"]:
                for u in unfilled_evts:
                    if not u["date"]:
                        continue
                    if r["body_admit"] or r["is_full_close"]:
                        if u["date"] <= r["date"]:
                            continue
                    else:
                        if u["date"] < r["date"]:
                            continue
                    if not _sem_compatible(v_exact, v_years, u["exact"], u["years"]):
                        continue
                    if not _types_compatible(v.recruit_types, u["types"]):
                        continue
                    if v_round is not None and u["round"] is not None and v_round != u["round"]:
                        continue
                    if v_subjs and u["subjects"] and not (v_subjs & u["subjects"]):
                        continue
                    superseded_by_reopen = True
                    break
            if superseded_by_reopen:
                continue

            status = ""
            matched_subjs: List[str] = []
            priority = 0

            if v_subjs and r["admitted_subjs"]:
                hit = (v_subjs & r["admitted_subjs"]) - r["unfilled_subjs"]
                if not hit:
                    continue
                matched_subjs = sorted(hit)
                if v_subjs <= hit or r["is_full_close"]:
                    status = "filled"
                    priority = 400
                else:
                    status = "partial"
                    priority = 250
            elif r["admitted_subjs"] and not v_subjs:
                if (v_round is not None and v_round == r["round"]) or r["is_full_close"] or (day_diff is not None and 0 <= day_diff <= 45):
                    matched_subjs = sorted(r["admitted_subjs"])[:6]
                    status = "filled" if r["is_full_close"] else "partial"
                    priority = 300 if status == "filled" else 200
                else:
                    continue
            else:
                # 放榜標題未列單科（如「第9次第5招代理教師甄選錄取名單」附 PDF）
                if v_subjs and (v_subjs & r["unfilled_subjs"]):
                    continue
                same_round = v_round is not None and r["round"] is not None and v_round == r["round"]
                tight_window = (
                    v_round is None
                    and r["round"] is None
                    and day_diff is not None
                    and 0 <= day_diff <= 35
                )
                if same_round or r["is_full_close"] or tight_window:
                    status = "filled"
                    matched_subjs = sorted(v_subjs)[:4] if len(v_subjs) <= 3 else []
                    priority = 350 if same_round else (320 if r["is_full_close"] else 180)
                else:
                    continue

            # 同等級優先取最新放榜公告
            date_ord = r["date"].toordinal() if r["date"] else 0
            cand_rank = (priority, date_ord)
            if best_match is None or cand_rank > (best_match[0], best_match[3]["date"].toordinal() if best_match[3]["date"] else 0):
                best_match = (priority, status, matched_subjs, r)

        if best_match is not None:
            _, status, matched_subjs, r = best_match
            v.filled_status = status
            v.filled_subjects = matched_subjs
            v.filled_by_title = r["title"]
            v.filled_by_url = r["url"]
            v.filled_by_date = r["date_str"]
            if status == "filled":
                filled_count += 1
            elif status == "partial":
                partial_count += 1

    return {"filled_count": filled_count, "partial_count": partial_count}


# ---------------------------------------------------------------------------
# 13. 智慧條件式 PDF 簡章缺額抽取器（v5.26：專門補抓「標題與網頁未寫科別／類別」之現行簡章）
# ---------------------------------------------------------------------------
_PDF_LAW_BOILERPLATE_RE = re.compile(
    r"(?:"
    r"(?:高級中等以下學校|公立中小學)?兼任[、,，]?代課及代理教師聘任辦法|"
    r"高級中等以下學校教師評審委員會設置辦法|"
    r"公立高級中等以下學校教師甄選作業要點|"
    r"教師法(?:暨其施行細則)?|教育人員任用條例(?:暨其施行細則)?|"
    r"其他證明文件[^。]{0,90}|"
    r"(?:如|含)本土語(?:言|文)?[^。)]{0,50}|"
    r"身心障礙應考人[^。]{0,100}|"
    r"大陸地區人民[^。]{0,80}|"
    r"原住民籍身分[^。]{0,80}|"
    r"12\s*年國民基本教育課程綱要[^。]{0,60}|"
    r"中等學校(?:任教科別|共同學科)[^。]{0,60}"
    r")"
)
_PDF_VACANCY_ANCHOR_RE = re.compile(
    r"(?:甄選[^。\n]{0,18}(?:科別|類科|名額|缺額)|招考[^。\n]{0,18}(?:科別|類科|名額|缺額)|"
    r"代理(?:代課)?教師(?:甄選)?科別|代課教師(?:甄選)?科別|兼任教師(?:甄選)?科別|"
    r"科別\s*(?:正取|名額|缺額|聘期)|缺額性質|甄選類別與名額|甄選類科與名額)"
)
_PDF_TYPE_MAP = (
    ("代理", re.compile(r"(?:代理教師|長期代理|短期代理|懸缺代理|代理聘期|甄選代理|招考代理|代理\s*\d+\s*名)")),
    ("代課", re.compile(r"(?:代課教師|鐘點代課|短期代課|甄選代課|招考代課|代課\s*\d+\s*名)")),
    ("兼課", re.compile(r"(?:兼任教師|兼課教師|外聘(?:術科)?教師|甄選兼任|招考兼任)")),
    ("獨招", re.compile(r"(?:專任教師甄選|正式教師甄選|甄選專任教師|甄選正式教師)")),
)


def extract_pdf_vacancy_facts(pdf_text: str) -> Tuple[List[str], List[str], str]:
    """
    從簡章 PDF 前段文字中，剝除「兼任代課及代理教師聘任辦法」等法規條文與「本土語／雙語加分證書」等無關資格條款，
    精準擷取該簡章真正招考的教職類別與科別，回傳 (types, subjects, summary_tag)。
    """
    if not pdf_text or not pdf_text.strip():
        return [], [], ""

    raw = normalize_text(pdf_text[:3200])
    # 先移除法規與附帶資格證書條文，避免「兼任代課及代理教師聘任辦法」或「本土語中高級認證」造成誤判
    cleaned = _PDF_LAW_BOILERPLATE_RE.sub(" ", raw)

    # 優先鎖定「甄選科別／名額／缺額性質」附近的語句視窗
    windows: List[str] = []
    for m in _PDF_VACANCY_ANCHOR_RE.finditer(cleaned):
        s = max(0, m.start() - 40)
        e = min(len(cleaned), m.end() + 420)
        windows.append(cleaned[s:e])
    focus = "\n".join(windows) if windows else cleaned[:1200]

    # 1. 從去法規後的簡章前段與缺額視窗抽取真實教職類別
    found_types: List[str] = []
    type_scope = f"{cleaned[:500]}\n{focus}"
    for t_name, pat in _PDF_TYPE_MAP:
        if pat.search(type_scope):
            found_types.append(t_name)

    # 2. 從缺額視窗精準抽取具體科別（排除只出現在報名資格證件欄的本土語／雙語干擾）
    found_subjs = _extract_concrete_subjects(focus)
    if not found_subjs and windows:
        # 備援：有些簡章的表格被 pypdf 排在第一頁最尾端（離開標題較遠），檢查前 1500 字去法規純文字
        found_subjs = _extract_concrete_subjects(cleaned[:1500])
    # 若單份簡章抽出過多科別（>10），僅保留前 8 科避免雜訊過長
    found_subjs = found_subjs[:8]

    if not found_types and not found_subjs:
        return [], [], ""

    parts: List[str] = []
    if found_types:
        lbl_map = {"代理": "代理教師", "代課": "代課教師", "兼課": "兼任教師", "獨招": "正式(獨招)"}
        parts.append("／".join(lbl_map.get(t, t) for t in found_types))
    if found_subjs:
        parts.append("科別：" + "、".join(found_subjs))
    summary_tag = "【簡章PDF核對】" + "｜".join(parts)
    return found_types, found_subjs, summary_tag


def needs_smart_pdf_enrichment(ann: Announcement) -> bool:
    """
    判斷單則公告是否符合「智慧條件式 PDF 自動補齊」條件（v5.26）：
    1. 尚未解析 PDF、非放榜／考務公告、非純幼兒園公告
    2. 屬於現行（active）有效簡章（不浪費時間下載歷史封存舊 PDF）
    3. 標題與網頁內文完全未標註具體科別，或標題未明標代理／代課／兼課（僅歸為獨招或空類別）
    """
    if not ann or ann.pdf_fetched or ann.is_result_notice or ann.is_kindergarten:
        return False
    if "【簡章PDF核對】" in (ann.snippet or ""):
        return False
    # 僅對現行公告自動補齊（若尚未計算 freshness，則當場計算）
    fresh = ann.freshness_status or compute_freshness_status(ann.published_date, ann.semesters, ann.title)
    if fresh != "active":
        return False
    # 確認有簡章 PDF 可抓
    has_pdf_att = any(
        isinstance(x, dict) and (".pdf" in str(x.get("url") or "").lower() or ".pdf" in str(x.get("name") or "").lower() or "downloadfile" in str(x.get("url") or "").lower())
        for x in (ann.attachment_urls or [])
    )
    is_direct_pdf = (ann.url or "").lower().split("?")[0].endswith(".pdf")
    if not has_pdf_att and not is_direct_pdf:
        return False

    att_names = " ".join(str(x.get("name") or "") for x in (ann.attachment_urls or []) if isinstance(x, dict))
    visible = f"{ann.title or ''} {ann.snippet or ''} {(ann.body_text or '')[:1200]} {att_names}"
    has_subject = bool(_extract_concrete_subjects(visible))
    if not has_subject:
        return True
    # 若類別空白，或標題沒寫「專任／正式」卻被預設歸成「獨招」（例如「第6次教師甄選簡章」實際是代理教師）
    rtypes = list(ann.recruit_types or [])
    if not rtypes:
        return True
    if rtypes == ["獨招"] and not re.search(r"(?:專任|正式)", ann.title or ""):
        return True
    return False


