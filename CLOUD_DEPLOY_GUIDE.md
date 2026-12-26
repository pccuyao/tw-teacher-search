# ☁️ 雲端免費架站＋專屬管理員後台 上線指南（v5.4）

本專案採用「**免費靜態公開網站 ＋ 無伺服器管理員後台 ＋ 自動增量排程**」架構：
- **公開網站 (`cloud_site/index.html`)**：訪客免費瀏覽全台灣 3,901 校與 5,072+ 筆教甄公告，網站每 60 秒輕量檢查 `data/meta.json`（僅 0.7 KB），只要後台更新，訪客頂部立刻跳出「🆕 後台已發布最新資料」一鍵即時重載！
- **管理員後台 (`cloud_site/admin.html`)**：僅持有您專屬 GitHub Token 的人才能修改資料（訪客無法操作），支援：
  1. ⚡ **一鍵觸發雲端爬蟲更新**（GitHub Actions 立即跑增量掃描並自動發布）
  2. 📤 **拖拉上傳本機台灣 IP 爬好的最新資料庫**（含教育部 `hr.k12ea.gov.tw` 完整資料），瀏覽器端自動壓縮並原子發布
  3. ✏️ **單筆公告手動新增／下架**（自動帶入 3,901 校名錄，即時增修）
  4. ☁️ **本機 Web GUI 內建一鍵雲端發布**（在台灣電腦跑完增量掃描直接一鍵同步上雲）

---

## 🚀 3 分鐘免費上線步驟（推薦：GitHub Pages）

### 步驟 1：建立 GitHub 倉庫並上傳本專案
1. 登入 [GitHub](https://github.com/new) 建立一個新倉庫（例如 `tw-teacher-search`，設為 **Public** 即可免費使用 GitHub Pages 與無限分鐘數公開 Actions）。
2. 將解壓後的整個資料夾（含 `cloud_site/`、`.github/workflows/`、`scraper/`、`data/`、`cloud_update.py`、`cloud_export.py`、`requirements.txt`）推送到 `main` 分支：
   ```bash
   git init -b main
   git add .
   git commit -m "Initial deploy v5.4"
   git remote add origin https://github.com/<你的帳號>/tw-teacher-search.git
   git push -u origin main
   ```

### 步驟 2：開啟 GitHub Pages
1. 到該倉庫的 **Settings → Pages**。
2. 在 **Build and deployment → Source** 選擇 **GitHub Actions**。
3. 稍等約 30 秒，您的公開網站即上線：
   - 🌐 **公開查詢網址（分享給大家）**：`https://<你的帳號>.github.io/tw-teacher-search/`
   - 🔐 **您的專屬管理員後台**：`https://<你的帳號>.github.io/tw-teacher-search/admin.html`

> **備選方案（Cloudflare Pages）**：若想使用 Cloudflare 台灣高速 CDN 節點，到 [Cloudflare Dashboard → Workers & Pages](https://dash.cloudflare.com/) 連結同一個 GitHub 倉庫，將 **Build output directory** 設為 `cloud_site`（Build command 留空）即可免費上線，且每次後台發布一樣會在 30 秒內自動更新！

### 步驟 3：建立專屬管理員金鑰（只給自己用）
1. 到 GitHub **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**。
2. **Repository access** 選擇 **Only select repositories** → 勾選 `tw-teacher-search`。
3. **Repository permissions** 僅需開啟 2 項：
   - **Contents**：`Read and write`
   - **Actions**：`Read and write`
4. 產生並複製 Token，開啟 `https://<你的帳號>.github.io/tw-teacher-search/admin.html`，填入倉庫名稱與 Token，按「🔌 儲存並驗證連線」即可開始使用（金鑰只存於您自己的瀏覽器，不會上傳或公開）。

---

## 💡 最佳實務：台灣本地 IP 完整同步（連選聘網也能抓）
- 雲端排程（GitHub Actions）每天台灣時間 **07:30、13:30、19:30** 會自動抓取可跨區存取的縣市平台與學校官網並更新公開網站。
- 若您想把受台灣地理 IP 限制的 **教育部 `hr.k12ea.gov.tw` 選聘網** 最新職缺一併同步給所有訪客：
  1. 在台灣電腦打開本機版 `python gui_app.py` → 執行增量或全面掃描。
  2. 直接在 **「3. 增量掃描與定時自動追蹤」分頁最下方的「☁️ 一鍵發布至雲端公開網站」**（或將 `data/precrawled_announcements.json` 拖進雲端 `/admin.html` 分頁 2）點擊發布。
  3. 約 30~60 秒後，所有正在瀏覽公開網站的使用者就會看到「🆕 後台已發布最新資料」的即時更新提示！
