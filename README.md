# 🎓 全台灣公私立教師甄選搜尋器（TW Teacher Search）

[![Version](https://img.shields.io/badge/version-v5.26-0284c7?style=flat-square)](https://github.com/pccuyao/tw-teacher-search)
[![Live Site](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-10b981?style=flat-square&logo=github)](https://pccuyao.github.io/tw-teacher-search/)
[![Schools](https://img.shields.io/badge/全台涵蓋校數-3%2C901%20校-2563eb?style=flat-square)](#資料覆蓋範圍)
[![Portals](https://img.shields.io/badge/官方入口網-20%20大平台-7c3aed?style=flat-square)](#資料覆蓋範圍)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Static UI](https://img.shields.io/badge/線上檢視端-純靜態%20HTML%20%2B%20Gzip-f59e0b?style=flat-square)](https://pccuyao.github.io/tw-teacher-search/)

> 整合全台灣 **22 縣市、3,901 所公私立高中職國中小與特教學校官網**，以及 **20 大教育部與縣市教育局官方教師甄選平台** 的自動化擷取、增量追蹤、通知推播與雲端靜態查詢系統。

🌐 **立即線上查詢（免安裝、支援手機與電腦）**：👉 **[https://pccuyao.github.io/tw-teacher-search/](https://pccuyao.github.io/tw-teacher-search/)**

---

## ✨ 核心功能特色

### 1. 全台完整校網與官方平台雙軌覆蓋
- **3,901 校官方網站名錄（`list.txt`）**：彙整教育部統計處最新公私立高中、高職、國中、國小與特教學校名錄，支援多型態校網 CMS 適配器與轉址追蹤（`<meta http-equiv="refresh">`、短頁 JS 轉址、`<iframe>`／`<frameset>`）。
- **20 大中央與縣市官方教師甄選平台**：直接介接教育部國教署代理代課平臺、全國高級中等以下學校教師選聘網、新北市教育局開放 JSON API、臺中／臺南／高雄等縣市官方招考平臺，並具備跨來源去重與交叉驗證機制。

### 2. 貼近十二年國教實務的精準條件查詢
- **完整學制與教職類別**：支援國小、國中、高中、高職、特教學校，以及 **代理、代課、兼課（兼任）、正式（獨招）** 多選篩選。
- **十二年國教課綱科別系統**：依 **`📚 八大領域`**（含藝能科：音樂、視藝／美術、表藝）、**`🌱 特殊分類`**（普通班、生活課程、特教、資優、全民國防）與 **`🔧 技職 15 群科`** 獨立分頁切換，亦可自由輸入關鍵字並自動展開同義詞。
- **精準學期判定與雜訊淨化**：依據「公告日期與考試日期」自動判定上下學期（預設 `115-2` 嚴格篩選），排除行政約僱、學生招生／藝才班鑑定、教案競賽等非教甄雜訊，並區分「招考中簡章」與「放榜／試場／成績公告」。
- **手動 PDF 簡章內文檢索**：可於進階設定中針對篩選結果手動啟動 PDF 簡章內文檢索，避免漏掉標題未寫科別的招考簡章。

### 3. 預設四層排序與手機優先體驗
- **預設四層排序**：**① 全台行政區由北至南 → ② 公告時間最晚至最早 → ③ 學制由高至低（高中→高職→國中→國小→特教） → ④ 信效度由高至低**。
- **響應式手機卡片排版**：手機端自動將寬表格轉為結構化卡片，提供「查看公告內文」「學校官網」並排大按鈕，零橫向捲動。
- **開發者資訊開關（預設關閉）**：一般畫面保持清爽；需要檢視資料品質時，可於「⚙️ 進階設定」勾選 **「🛠️ 顯示開發者資訊」**，展開信效度等級分數（A/B/C）、跨版本升級標記與條件匹配總分明細。

### 4. 本機增量監視、Webhook 通知與雲端靜態發布分離架構
- **全面爬取 × 增量掃描全域互斥鎖**：內建 `CrawlOpGuard` 防止全面爬取與增量追蹤重疊執行，並以 ETag／Last-Modified／指紋比對僅追蹤最新異動。
- **本機 Webhook 與 GitHub Pages 獨立定時排程**：可在本機設定指定科別的即時通知（Discord / Slack / 自訂 Webhook，消息前綴直接標示命中科別），同時依獨立間隔將最新靜態壓縮資料推播至 GitHub Pages，使用者重新整理網頁即可取得最新招考資訊。
- **跨版本資料自洽與無損升級**：內建穩定 `uid`、CRDT 單調合併、滾動壓縮備份、啟動前 4 階段健康檢查（Pre-Flight Check）與動態學年分層（現行／近期／歷史封存），確保各版本資料無縫相容、不重複亦不遺失。

---

## 🏗️ 系統架構

```mermaid
flowchart LR
    A["🇹🇼 本機端（台灣 IP）<br/>Web GUI / CLI / 定時排程"] --> B["20 大官方入口網 ＋ 3,901 校官網<br/>非同步爬蟲與內文／PDF 解析"]
    B --> C["資料清洗、信效度評級<br/>與跨版本 CRDT 合併引擎"]
    C --> D["💾 AppData 持久化儲存<br/>基準資料庫・備份・金鑰設定"]
    C --> E["🔔 本機 Webhook 即時推播<br/>依自訂科別獨立發送通知"]
    C --> F["☁️ 靜態壓縮檔推播<br/>cloud_site/data/*.json.gz"]
    F --> G["🌐 GitHub Pages 公開檢視網站<br/>純靜態網頁・零伺服器成本・手機友善"]
```

---

## 🚀 快速開始

### 方式一：直接使用線上公開查詢網站（最推薦）
無需安裝任何軟體，直接開啟瀏覽器即可查詢與匯出 CSV：
- 👉 **[https://pccuyao.github.io/tw-teacher-search/](https://pccuyao.github.io/tw-teacher-search/)**

### 方式二：在本機啟動完整 Web GUI（含即時爬取、增量監視、Webhook 與 GitHub 推播）

> **環境需求**：Python 3.10 以上（建議 3.11 / 3.12）。啟動腳本會自動檢查並安裝 `requirements.txt` 所需相依套件，且於啟動前自動執行版本與本機資料核對。

#### Windows
1. 下載並解壓縮專案（或 `git clone https://github.com/pccuyao/tw-teacher-search.git`）。
2. 雙擊執行 **`啟動搜尋器_Windows.bat`**，系統會自動安裝相依套件並開啟瀏覽器操作介面。

#### macOS / Linux
```bash
git clone https://github.com/pccuyao/tw-teacher-search.git
cd tw-teacher-search
chmod +x 啟動搜尋器_Mac_Linux.sh
./啟動搜尋器_Mac_Linux.sh
```

#### 指令列（CLI）操作範例
```bash
# 安裝相依套件
pip install -r requirements.txt

# 啟動本機 Web GUI 伺服器
python gui_app.py

# 查詢 115-2 學期高中／國中代理與代課（音樂、視藝、表藝）
python teacher_search.py --levels 高中 國中 --types 代理 代課 --semester 115-2 --subjects 音樂 視藝 表藝

# 產生單一免安裝離線純網頁檔（tw_teacher_search_full_vX.Y.html）
python build_standalone_web.py
```

> **為什麼即時爬蟲需要在本機執行？**
> 1. 瀏覽器同源政策（CORS）不允許純靜態網頁直接跨網域抓取數千所 `.edu.tw` 校網與 PDF 簡章。
> 2. 部分教育部／縣市伺服器僅允許台灣本地 IP 存取；透過本機台灣網路端定期爬取並推播靜態壓縮檔至 GitHub Pages，即可兼顧「完整資料覆蓋」與「公開高速零成本檢視」。

---

## 🌐 資料覆蓋範圍

本專案預建全台 **3,901 校** 官網名錄（`list.txt`）並直接串接以下 **20 大官方教師甄選平台**：

| 範圍 | 官方平台來源 |
| :--- | :--- |
| **全國性（3）** | 教育部國教署國中小代理代課平臺（`hr.k12ea.gov.tw`）、全國高級中等以下學校教師選聘網（`personnel.k12ea.gov.tw/tsn/`）、國北教大師培處教師職缺彙整（`ote.ntue.edu.tw`） |
| **北部（4）** | 新北市教育局電子公告開放 JSON API（`esa.ntpc.edu.tw`）、桃園市教育局、新竹市教育網（`hc.edu.tw/job/`）、宜蘭縣教育處公告系統（`ilcmain.ilc.edu.tw`） |
| **中部（5）** | 苗栗縣教育處、臺中市教育局甄選介聘公告（`tc.edu.tw`）、彰化縣甄選介聘天地（`volunteer.chc.edu.tw`）、南投縣校園徵才（`sso.ntct.edu.tw`）、雲林縣教育網 |
| **南部（5）** | 嘉義市教育處、嘉義縣教育資訊網（`cyc.edu.tw`）、臺南市代課人力銀行（`104.tn.edu.tw`）、高雄市教育局甄選公告網（`employ.kh.edu.tw`）、屏東縣教育處 |
| **東部與離島（3）** | 花蓮縣教育處學校公告（`news.hlc.edu.tw`）、臺東縣教育處各校甄選（`portal.boe.ttct.edu.tw`）、連江縣教育處（`matsu.edu.tw`） |

---

## 📁 專案目錄結構

```text
tw-teacher-search/
├── cloud_site/                 # GitHub Pages 純靜態公開查詢網站（index.html + data/*.json.gz）
├── web/                        # 本機 Web GUI 前端介面
├── scraper/                    # 核心爬蟲、分類與資料治理模組
│   ├── portal_adapters.py      # 20 大官方入口網適配器
│   ├── cms_adapters.py         # 各式校網 CMS 適配器與轉址追蹤
│   ├── body_fetcher.py         # 公告內文與 PDF 簡章文字擷取
│   ├── classifier.py           # 學制／教職類別／學期／科別分類與信效度評級
│   ├── curriculum.py           # 十二年國教八大領域、特殊分類與技高 15 群科定義
│   ├── change_tracker.py       # 增量變動偵測、全域互斥鎖與 Webhook 格式化
│   ├── data_migrator.py        # 跨版本 UID、CRDT 合併、備份與學年分層升級
│   ├── preflight.py            # 啟動前 4 階段版本與資料完整性核對
│   └── version.py              # 專案版本號與 Schema 版本常數
├── gui_app.py                  # 本機 Web GUI 後端伺服器與獨立排程器
├── teacher_search.py           # CLI 命令列搜尋工具
├── precrawl_all.py             # 全台全面爬取建立基準資料庫腳本
├── cloud_export.py             # 靜態壓縮資料（.json.gz / meta.json）匯出器
├── cloud_publisher.py          # GitHub 公開站台自動推播模組
├── build_standalone_web.py     # 免安裝單一離線 HTML 建置腳本
├── package_release.py          # 版本打包腳本（本機工具包 ZIP + 離線 HTML）
├── list.txt                    # 全台灣 3,901 校公私立官方網站總表
├── 啟動搜尋器_Windows.bat      # Windows 一鍵啟動腳本
└── 啟動搜尋器_Mac_Linux.sh     # macOS / Linux 一鍵啟動腳本
```

---

## 👨‍💻 關於作者（Author）

- **作者**：**姚老師**
- **聯絡信箱**：[pccuyao.natsu@gmail.com](mailto:pccuyao.natsu@gmail.com)（歡迎來信交流、回報遺漏學校／平台或分享使用回饋！）
- **GitHub**：[@pccuyao](https://github.com/pccuyao)

本專案最初是為了減輕第一線代理、代課、兼任及報考教師四處翻找各縣市教育局與數千所校網公告的時間成本而建立。如果你在找教職的過程中覺得這個工具對你有幫助，歡迎給專案一顆 ⭐ **Star**，或來信與我分享你的想法與建議！

---

## 🤝 參與貢獻與問題回報

歡迎透過 [GitHub Issues](https://github.com/pccuyao/tw-teacher-search/issues) 或 Pull Request 協助專案變得更好：
- 回報網址失效、改版或尚未收錄的學校官網與縣市平台
- 協助改進特定校網 CMS 的解析規則或科別關鍵字字典
- 提出介面體驗與篩選邏輯優化建議

---

## ⚠️ 免責聲明

本工具所彙整之教師甄選公告皆取自各級學校官方網站及政府公開教育資訊平台，僅供考情整理與快速檢索參考。實際報名資格、甄試日期、名額異動與簡章規定，請務必以**各招考學校與主管教育機關之正式公告原件**為準。
