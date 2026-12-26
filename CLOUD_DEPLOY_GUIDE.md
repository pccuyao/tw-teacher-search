# ☁️ 本機即時監視推播 → GitHub 公開檢視網站 使用指南（v5.5）

本架構將「**資料爬取與監視（台灣本機）**」與「**公開免費檢視（GitHub Pages）**」完全分離，兼顧零地理封鎖、最高安全性與免費即時公開：

1. **🖥️ 本機端（台灣原生 IP，完整保留原本所有功能）**
   - 執行 `python gui_app.py`（或雙擊啟動檔）照常進行全面爬取、條件篩選、PDF 內文檢索、定時增量監視。
   - **🔔 本機 Webhook（Discord / Slack / 自訂）**：維持完全獨立運作，偵測到符合你個人篩選條件的新缺額即刻推播通知，不受雲端推送影響。
   - **☁️ GitHub 公開站自動推播**：在分頁 **「3. 增量掃描與定時自動追蹤」** 最下方設定一次倉庫（預設 `pccuyao/tw-teacher-search`）與 Token，勾選 **「⚡ 定時／手動增量監視有新變動時，自動推送最新資料至 GitHub 公開站」** 並按儲存（安全存於本機 `data/cloud_sync.json`，絕不對外公開）。之後本機每次監視抓到新變動，都會自動將最新資料庫壓縮並原子推上 GitHub！
   - 若偏好無頭終端機常駐監視，也可執行：
     ```bash
     python teacher_search.py --incremental --watch 30 --webhook "<你的Webhook>" --cloud-push
     ```

2. **🌐 雲端 GitHub Pages（純檢視公開端，無網頁後台）**
   - 公開網址：`https://pccuyao.github.io/tw-teacher-search/`
   - **純粹唯讀檢視介面**：訪客只能瀏覽、篩選、排序與匯出 CSV，沒有任何後台入口或修改權限。
   - 本機一推播新資料，GitHub Pages 約 **30 秒內自動重新部署**；線上訪客每 **60 秒** 自動偵測 `data/meta.json` 變動，立刻跳出「🆕 已收到最新推播資料」提示並可一鍵重載！
   - 雲端 GitHub Actions 已關閉海外自動定時爬蟲，確保線上資料 100% 與你本機台灣 IP（含教育部選聘網）同步、絕不互相覆蓋。
