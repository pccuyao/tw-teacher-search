#!/usr/bin/env python3
"""
將全台灣 3,891 校官網清單（list.txt）與預先爬取完成的全部 2,217 筆真實教師甄選公告
壓縮打包成「單一純網頁檔 tw_teacher_search_full.html」：
  - 免安裝 Python、免伺服器、免外部 CDN
  - 雙擊用 Chrome / Edge / Safari 開啟，或直接上傳 GitHub Pages / Netlify 即可線上執行
  - 內建瀏覽器原生 gzip 解壓（DecompressionStream），開頁 0.05 秒內載入全部 2,217 筆公告與 3,891 校清單
"""

from __future__ import annotations

import base64
import gzip
import json
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>全台灣公私立教師甄選搜尋器（純網頁完整版）</title>
  <style>
    :root {
      --bg: #f8fafc; --card: #ffffff; --sub: #f1f5f9; --border: #cbd5e1;
      --fg: #0f172a; --muted: #475569; --primary: #0284c7; --primary-h: #0369a1;
      --ok: #059669; --warn: #d97706; --err: #dc2626; --link: #0284c7;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0f172a; --card: #1e293b; --sub: #162033; --border: #334155;
        --fg: #f1f5f9; --muted: #94a3b8; --primary: #38bdf8; --primary-h: #0ea5e9;
        --ok: #34d399; --warn: #fbbf24; --err: #f87171; --link: #38bdf8;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; background: var(--bg); color: var(--fg);
      font-family: "Noto Sans TC", "Microsoft JhengHei", system-ui, -apple-system, sans-serif;
      font-size: 14px; line-height: 1.5;
    }
    .wrap { max-width: 1240px; margin: 0 auto; padding: 16px; }
    header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding-bottom: 12px; border-bottom: 1px solid var(--border); margin-bottom: 14px; }
    h1 { margin: 0; font-size: 1.28rem; }
    .sub-info { font-size: 12px; color: var(--muted); margin-top: 3px; }
    .pill { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; padding: 4px 10px; border-radius: 999px; background: var(--card); border: 1px solid var(--border); color: var(--muted); }
    .tabs { display: flex; gap: 8px; overflow-x: auto; white-space: nowrap; margin-bottom: 14px; padding-bottom: 2px; }
    .tab-btn {
      padding: 8px 14px; border-radius: 8px; border: 1px solid var(--border);
      background: var(--card); color: var(--muted); font-size: 13px; font-weight: 700; cursor: pointer;
    }
    .tab-btn.active { background: var(--primary); color: #fff; border-color: var(--primary); }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; margin-bottom: 14px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(225px, 1fr)); gap: 12px; }
    label.ft { display: block; font-size: 12px; font-weight: 700; color: var(--muted); margin-bottom: 6px; }
    .chips { display: flex; flex-wrap: wrap; gap: 6px; }
    .chip {
      padding: 5px 11px; border-radius: 999px; font-size: 12px; font-weight: 600;
      border: 1px solid var(--border); background: var(--sub); color: var(--muted); cursor: pointer; user-select: none;
    }
    .chip.on { background: var(--primary); color: #fff; border-color: var(--primary); }
    input[type="text"], select {
      width: 100%; padding: 7px 10px; border-radius: 8px; border: 1px solid var(--border);
      background: var(--sub); color: var(--fg); font-size: 13px;
    }
    .quick-row { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }
    .qbtn {
      padding: 2px 8px; font-size: 12px; border-radius: 6px; border: 1px solid var(--border);
      background: var(--sub); color: var(--muted); cursor: pointer;
    }
    .qbtn:hover { color: var(--fg); border-color: var(--primary); }
    .actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--border); }
    .btn {
      padding: 7px 14px; border-radius: 8px; border: 1px solid var(--border);
      background: var(--sub); color: var(--fg); font-size: 13px; font-weight: 600; cursor: pointer;
    }
    .btn-primary { background: var(--primary); border-color: var(--primary); color: #fff; }
    .btn-primary:hover { background: var(--primary-h); }
    .btn:disabled { opacity: 0.45; cursor: not-allowed; }
    .table-wrap { overflow-x: auto; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 9px 8px; border-bottom: 1px solid var(--border); vertical-align: top; }
    th { font-size: 12px; color: var(--muted); background: var(--sub); position: sticky; top: 0; }
    tr:hover td { background: var(--sub); }
    a { color: var(--link); text-decoration: none; word-break: break-all; }
    a:hover { text-decoration: underline; }
    .tag { display: inline-block; font-size: 11px; padding: 1px 7px; border-radius: 6px; border: 1px solid var(--border); background: var(--sub); margin: 1px 3px 1px 0; }
    .tag-type { border-color: var(--primary); color: var(--primary); }
    .tag-exact { border-color: var(--ok); color: var(--ok); }
    .tag-res { border-color: var(--warn); color: var(--warn); }
    .hidden { display: none; }
    .kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 14px; }
    .kpi { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px; }
    .kpi .k-label { font-size: 12px; color: var(--muted); }
    .kpi .k-val { font-size: 1.35rem; font-weight: 800; margin-top: 2px; }
    .portal-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; }
    .portal-card { background: var(--sub); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; }
    .pdf-card { background: var(--card); border: 1.5px dashed #9333ea; border-radius: 12px; padding: 14px 16px; margin-bottom: 14px; }
    .pdf-card.active-pdf { border-style: solid; box-shadow: 0 0 0 2px rgba(147,51,234,0.12); }
    .btn-arts { background: #9333ea; border-color: #9333ea; color: #fff; }
    .tag-pdf { border-color: #9333ea; color: #9333ea; }
    .tag-date { border-color: var(--ok); color: var(--ok); font-family: monospace; font-weight: 700; }
    .tag-grade-a { border-color: #16a34a; color: #15803d; background: #dcfce7; font-weight: 700; }
    .tag-grade-b { border-color: #2563eb; color: #1d4ed8; background: #dbeafe; font-weight: 700; }
    .tag-grade-c { border-color: #d97706; color: #b45309; background: #fef3c7; }
    .tag-multi { border-color: #7c3aed; color: #6d28d9; background: #ede9fe; font-weight: 700; }
    .tag-archive { border-color: #64748b; color: #475569; background: #e2e8f0; }
    .tag-filled { border-color: #dc2626; color: #b91c1c; background: #fee2e2; font-weight: 700; }
    .tag-partial { border-color: #d97706; color: #b45309; background: #fef3c7; font-weight: 700; }
    .filled-proof { font-size: 12px; color: #b91c1c; margin-top: 3px; line-height: 1.4; }
    .filled-proof a { color: #b91c1c; font-weight: 600; }
    @media (prefers-color-scheme: dark) {
      .tag-grade-a { background: #14532d; color: #86efac; }
      .tag-grade-b { background: #1e3a8a; color: #93c5fd; }
      .tag-grade-c { background: #78350f; color: #fde68a; }
      .tag-multi { background: #4c1d95; color: #ddd6fe; }
      .tag-archive { background: #334155; color: #cbd5e1; }
      .tag-filled { background: #7f1d1d; color: #fecaca; border-color: #f87171; }
      .tag-partial { background: #78350f; color: #fde68a; border-color: #fbbf24; }
      .filled-proof, .filled-proof a { color: #fca5a5; }
    }
    .excerpt { font-size: 12px; color: var(--muted); background: var(--sub); border-left: 3px solid #9333ea; padding: 4px 8px; margin-top: 4px; border-radius: 4px; }
    .att-list { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 4px; }
    .att-pill { display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 6px; border: 1px solid var(--border); background: var(--sub); color: var(--fg); max-width: 340px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .att-pill:hover { border-color: #9333ea; color: #9333ea; text-decoration: none; }
    input[type="date"] { padding: 7px 9px; border-radius: 8px; border: 1px solid var(--border); background: var(--sub); color: var(--fg); font-size: 13px; }
    .chip-arts { border-color: #9333ea; color: #9333ea; }
    .chip-arts.on { background: #9333ea; color: #fff; border-color: #9333ea; }
    .subj-picker { margin-top: 8px; border: 1px solid var(--border); border-radius: 10px; background: var(--sub); padding: 9px 10px; }
    .subj-picker-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 8px; }
    .subj-cat-tabs { display: flex; flex-wrap: wrap; gap: 5px; }
    .subj-cat-btn { padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; border: 1px solid var(--border); background: var(--card); color: var(--muted); cursor: pointer; }
    .subj-cat-btn.active { background: var(--primary); color: #fff; border-color: var(--primary); }
    .subj-domain-list { display: flex; flex-direction: column; gap: 6px; }
    .subj-domain-row { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 6px; padding: 5px 8px; border-radius: 8px; background: var(--card); border: 1px solid var(--border); }
    .subj-domain-lbl { font-size: 12px; font-weight: 700; color: var(--fg); min-width: 145px; padding-top: 3px; flex-shrink: 0; }
    .subj-domain-chips { display: flex; flex-wrap: wrap; gap: 5px; flex: 1; }
    .subj-domain-chips .chip { padding: 3px 9px; font-size: 12px; }
    .adv-panel {
      margin-top: 10px; padding: 12px; border-radius: 10px;
      background: var(--sub); border: 1px dashed var(--border);
    }
    .adv-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }
    .score-lbl { display: none; }
    body:not(.show-dev-info) .tag-dev,
    body:not(.show-dev-info) .col-score { display: none !important; }
    .link-btn-lbl { display: none; }
    .link-url-full { display: inline; }
    .link-actions { display: flex; flex-direction: column; gap: 3px; margin-top: 5px; }
    .link-act-item { font-size: 12px; color: var(--muted); }
    .ann-title { font-weight: 600; line-height: 1.45; }
    .ann-snippet { font-size: 12px; color: var(--muted); margin-top: 3px; line-height: 1.45; }
    .tag-grp { margin-top: 2px; }
    .tag-grp:first-child { margin-top: 0; }
    .date-wrap { margin-top: 3px; }
    html, body { max-width: 100%; overflow-x: hidden; }
    @media (max-width: 768px) {
      .wrap { padding: 10px 10px 32px; }
      header { gap: 8px; padding-bottom: 10px; margin-bottom: 10px; }
      header > div:last-child { width: 100%; }
      h1 { font-size: 1.05rem; line-height: 1.35; }
      .tabs { gap: 6px; margin-bottom: 10px; padding-bottom: 4px; -webkit-overflow-scrolling: touch; scrollbar-width: none; }
      .tabs::-webkit-scrollbar { display: none; }
      .tab-btn { flex-shrink: 0; padding: 8px 12px; font-size: 12.5px; min-height: 38px; }
      .card, .pdf-card { padding: 12px; border-radius: 12px; margin-bottom: 10px; }
      .grid, .adv-grid { grid-template-columns: 1fr; gap: 10px; }
      .kpi-grid { grid-template-columns: repeat(2, 1fr); gap: 8px; }
      .portal-grid { grid-template-columns: 1fr; }
      input[type="text"], input[type="date"], select { font-size: 16px; min-height: 40px; }
      .btn { min-height: 38px; padding: 8px 12px; font-size: 13px; }
      .subj-domain-list { max-height: 215px; overflow-y: auto; -webkit-overflow-scrolling: touch; padding-right: 2px; }
      .subj-domain-row { flex-direction: column; gap: 5px; padding: 7px 8px; }
      .subj-domain-lbl { min-width: 0; padding-top: 0; font-size: 12.5px; }
      .subj-domain-chips .chip { padding: 5px 10px; font-size: 12.5px; }
      .subj-cat-btn { padding: 6px 10px; min-height: 34px; }
      .actions { flex-direction: column; align-items: stretch; gap: 8px; }
      .actions > div { width: 100%; }
      .pager-controls { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; }
      .pager-controls select { width: 100% !important; }
      #allQuickKw, #allDateRange, #allSortBy, #resSortBy, #resBatchSize, #pdfOfflineInput {
        width: 100% !important; min-width: 0 !important; flex: 1 1 100% !important;
      }
      #dateFrom, #dateTo { width: calc(50% - 14px) !important; flex: 1 1 120px; }
      .att-list { gap: 6px; margin-top: 8px; }
      .att-pill { max-width: 100%; white-space: normal; word-break: break-word; padding: 6px 10px; font-size: 12px; border-radius: 8px; }
      .table-card-wrap { background: transparent !important; border: none !important; overflow: visible !important; }
      .table-card-wrap .table-wrap { overflow-x: visible; }
      table.card-table, table.card-table thead, table.card-table tbody, table.card-table tr, table.card-table td { display: block; width: 100%; }
      table.card-table thead { display: none; }
      table.card-table tbody tr {
        background: var(--card); border: 1px solid var(--border); border-radius: 12px;
        margin: 0 0 11px 0; padding: 12px 13px; box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05);
      }
      table.card-table tbody tr:hover td { background: transparent; }
      table.card-table tbody td { border: none; padding: 2px 0; font-size: 13.5px; word-break: break-word; }
      table.card-table tbody td[colspan] { display: block !important; width: 100% !important; text-align: center !important; padding: 18px 8px !important; }

      table.ann-card-table tbody tr.ann-row {
        display: grid;
        grid-template-columns: auto 1fr auto;
        grid-template-areas:
          "school school school"
          "idx    loc    score"
          "tags   tags   tags"
          "main   main   main";
        align-items: center;
        row-gap: 4px;
        column-gap: 6px;
        padding: 13px 14px;
        border-radius: 14px;
        margin: 0 0 12px 0;
        box-shadow: 0 2px 8px rgba(15, 23, 42, 0.06);
      }
      table.ann-card-table.no-score tbody tr.ann-row {
        grid-template-areas:
          "school school school"
          "idx    loc    loc"
          "tags   tags   tags"
          "main   main   main";
      }
      table.ann-card-table tbody tr.ann-row td { width: auto; padding: 0; }
      table.ann-card-table tbody tr.ann-row td.col-school {
        grid-area: school;
        display: flex; align-items: flex-start; justify-content: space-between; gap: 8px;
      }
      table.ann-card-table tbody tr.ann-row td.col-school .school-name { font-size: 15.5px; font-weight: 800; color: var(--fg); line-height: 1.3; }
      table.ann-card-table tbody tr.ann-row td.col-school .date-wrap { margin-top: 0; flex-shrink: 0; }
      table.ann-card-table tbody tr.ann-row td.col-school .tag-date { font-size: 11.5px; padding: 2px 8px; margin: 0; border-radius: 999px; }
      table.ann-card-table tbody tr.ann-row td.col-idx { grid-area: idx; font-size: 11.5px; font-weight: 700; color: var(--muted); }
      table.ann-card-table tbody tr.ann-row td.col-idx::before { content: "#"; }
      table.ann-card-table tbody tr.ann-row td.col-loc { grid-area: loc; display: flex; flex-wrap: wrap; align-items: center; gap: 4px; font-size: 12px; color: var(--muted); }
      table.ann-card-table tbody tr.ann-row td.col-loc .loc-city { font-weight: 600; color: var(--muted); }
      table.ann-card-table tbody tr.ann-row td.col-loc .loc-city::after { content: "·"; margin-left: 4px; opacity: 0.6; }
      table.ann-card-table tbody tr.ann-row td.col-loc .loc-meta { font-size: 12px; color: var(--muted); }
      table.ann-card-table tbody tr.ann-row td.col-score { grid-area: score; font-size: 11px; font-weight: 600; color: var(--muted); text-align: right; background: var(--sub); padding: 1px 7px; border-radius: 999px; }
      table.ann-card-table tbody tr.ann-row td.col-score .score-lbl { display: inline; font-weight: 500; }
      table.ann-card-table tbody tr.ann-row td.col-tags { grid-area: tags; display: flex; flex-wrap: wrap; align-items: center; gap: 4px; margin-top: 4px; padding-bottom: 8px; border-bottom: 1px solid var(--border); }
      table.ann-card-table tbody tr.ann-row td.col-tags .tag-grp { display: contents; }
      table.ann-card-table tbody tr.ann-row td.col-tags .tag { margin: 0; font-size: 11px; padding: 2px 7px; border-radius: 6px; line-height: 1.35; }
      table.ann-card-table tbody tr.ann-row td.col-tags .tag-empty { display: none; }
      table.ann-card-table tbody tr.ann-row td.col-main { grid-area: main; margin-top: 4px; }
      table.ann-card-table tbody tr.ann-row .ann-title { font-size: 15px; font-weight: 700; line-height: 1.45; color: var(--fg); }
      table.ann-card-table tbody tr.ann-row .ann-snippet { font-size: 12.5px; color: var(--muted); margin-top: 5px; line-height: 1.5; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
      table.ann-card-table tbody tr.ann-row .link-actions { flex-direction: row; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
      table.ann-card-table tbody tr.ann-row .link-url-full { display: none; }
      table.ann-card-table tbody tr.ann-row .link-btn-lbl { display: inline-flex; align-items: center; gap: 4px; }
      table.ann-card-table tbody tr.ann-row .link-act-item { flex: 1 1 auto; }
      table.ann-card-table tbody tr.ann-row .link-act-item a { display: inline-flex; align-items: center; justify-content: center; width: 100%; padding: 8px 11px; border-radius: 9px; font-size: 13px; font-weight: 700; text-decoration: none; white-space: nowrap; }
      table.ann-card-table tbody tr.ann-row .link-act-primary a { background: rgba(2, 132, 199, 0.1); color: var(--primary); border: 1px solid rgba(2, 132, 199, 0.32); }
      table.ann-card-table tbody tr.ann-row .link-act-school a { background: var(--sub); color: var(--fg); border: 1px solid var(--border); }
    }
    .btn-gh {
      display: inline-flex; align-items: center; gap: 5px;
      text-decoration: none; color: var(--fg);
    }
    .btn-gh:hover { text-decoration: none; border-color: var(--primary); color: var(--primary); }
  </style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>🎓 全台灣公私立教師甄選搜尋器（免安裝純網頁完整版 v5.26）</h1>
      <div class="sub-info" id="headerSub">正在載入內建全台 3,901 校與預爬公告資料庫（v5.26・智慧條件式 PDF 科別補齊・放榜核對已招滿標記）...</div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
      <span class="pill" id="dbBadge">載入中...</span>
      <button class="btn btn-primary" onclick="exportFilteredCSV()">📥 匯出查詢結果 CSV</button>
      <a class="btn btn-gh" id="ghRepoLink" href="https://github.com/pccuyao/tw-teacher-search" target="_blank" rel="noopener" title="前往 GitHub 檢視原始碼與專案說明">
        <svg width="15" height="15" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg>
        <span>GitHub</span>
      </a>
    </div>
  </header>

  <div class="tabs">
    <button class="tab-btn active" id="tb-search" onclick="switchTab('search')">🔍 條件查詢</button>
    <button class="tab-btn" id="tb-all" onclick="switchTab('all')">📋 公告總覽</button>
    <button class="tab-btn" id="tb-schools" onclick="switchTab('schools')">🏫 校網清單</button>
    <button class="tab-btn" id="tb-portals" onclick="switchTab('portals')">🌐 資料來源統計</button>
  </div>

  <!-- TAB 2: UNFILTERED FULL LIST -->
  <section id="tab-all" class="hidden">
    <div class="card">
      <div class="actions" style="margin-top:0;padding-top:0;border-top:none;">
        <div id="allMeta" style="font-size:13px;font-weight:700;">載入整組未篩選名單中...</div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <input id="allQuickKw" type="text" placeholder="簡易關鍵字找尋整組名單..." style="width:185px;" oninput="renderAllPool(0)" />
          <select id="allDateRange" style="width:auto;" onchange="renderAllPool(0)">
            <option value="">📅 全部日期</option>
            <option value="3">📅 近 3 天</option>
            <option value="7">📅 近 7 天</option>
            <option value="14">📅 近 14 天</option>
            <option value="30">📅 近 30 天</option>
            <option value="90">📅 近 90 天</option>
            <option value="dated">📅 僅限有日期</option>
          </select>
          <select id="allSortBy" style="width:auto;" onchange="renderAllPool(0)">
            <option value="default">排序：預設（北至南→最新→學制→信效度）</option>
            <option value="date_desc">排序：公告日期 新 → 舊</option>
            <option value="date_asc">排序：公告日期 舊 → 新</option>
            <option value="city">排序：縣市由北至南／校名</option>
          </select>
          <button class="btn btn-primary" onclick="switchTab('search')">⬅ 🔍 返回條件篩選</button>
          <button class="btn" id="allPrev" onclick="pageAll(-1)">⬅ 上一頁</button>
          <span id="allPage" style="font-size:12px;color:var(--muted);"></span>
          <button class="btn" id="allNext" onclick="pageAll(1)">下一頁 ➡</button>
        </div>
      </div>
    </div>
    <div class="card table-card-wrap" style="padding:0;overflow:hidden;">
      <div class="table-wrap">
        <table class="card-table ann-card-table no-score">
          <thead>
            <tr>
              <th style="width:46px">#</th>
              <th style="width:115px">縣市／級別</th>
              <th style="width:165px">學校名稱／公告日</th>
              <th style="width:120px">類別／學期</th>
              <th>公告標題、公告內文網址、附加檔案與學校官網（未篩選）</th>
            </tr>
          </thead>
          <tbody id="allTbody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TAB 1: RECRUITMENT SEARCH (DEFAULT ACTIVE) -->
  <section id="tab-search">
    <div class="card">
      <div class="grid">
        <div>
          <label class="ft">1. 學校級別（可多選，全不選＝全部）</label>
          <div class="chips" id="levelChips"></div>
        </div>
        <div>
          <label class="ft">2. 教職類別（可多選）</label>
          <div class="chips" id="typeChips"></div>
        </div>
        <div>
          <label class="ft" for="citySel">3. 限定縣市</label>
          <select id="citySel" onchange="runSearch(0)"><option value="">全台灣（不限縣市）</option></select>
        </div>
        <div>
          <label class="ft" for="ownSel">4. 公私立別</label>
          <select id="ownSel" onchange="runSearch(0)">
            <option value="全部">公私立全部</option>
            <option value="公立">僅公立</option>
            <option value="私立">僅私立</option>
          </select>
        </div>
        <div>
          <label class="ft" for="kwInput">5. 標題／校名關鍵字</label>
          <input id="kwInput" type="text" placeholder="輸入校名或任意字詞..." oninput="scheduleSearch()" />
        </div>
      </div>

      <!-- 6. 科別設定（預設僅顯示八大領域；特殊分類／技職 15 群科改為獨立切換，不干擾手機版型） -->
      <div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border);">
        <label class="ft" for="subjInput">6. 📚 科別設定（預設八大領域；特殊分類／技職 15 群科請點下方切換，可自由輸入）</label>
        <input id="subjInput" type="text" placeholder="留空不限科別；可手動輸入任意科別，或點選下方領域按鈕..." oninput="syncSubjectPicker('subjPickerMain','subjInput'); scheduleSearch()" />
        <div id="subjPickerMain" class="subj-picker"></div>
      </div>

      <!-- 7. 公告日期篩選與結果排列（預設收合狀態，有需要再打開） -->
      <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border);">
        <button type="button" class="btn" id="dateSortToggleBtn" onclick="toggleDateSortPanel()">7. 📅 公告日期篩選與結果排列（目前：不限日期・預設排序） ▾</button>
        <div id="dateSortPanel" class="adv-panel hidden">
          <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
            <div class="chips" id="dateQuickChips">
              <span class="chip on" data-days="" onclick="applyDatePreset(this,'')">不限日期</span>
              <span class="chip" data-days="3" onclick="applyDatePreset(this,'3')">近 3 天</span>
              <span class="chip" data-days="7" onclick="applyDatePreset(this,'7')">近 7 天</span>
              <span class="chip" data-days="14" onclick="applyDatePreset(this,'14')">近 14 天</span>
              <span class="chip" data-days="30" onclick="applyDatePreset(this,'30')">近 30 天</span>
              <span class="chip" data-days="90" onclick="applyDatePreset(this,'90')">近 90 天</span>
            </div>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
              <span style="font-size:12px;color:var(--muted);">自訂區間：</span>
              <input type="date" id="dateFrom" style="width:148px;" onchange="onCustomDateChange()" />
              <span style="font-size:12px;color:var(--muted);">～</span>
              <input type="date" id="dateTo" style="width:148px;" onchange="onCustomDateChange()" />
            </div>
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;color:var(--muted);cursor:pointer;">
              <input type="checkbox" id="onlyWithDate" onchange="updateDateSortToggleLabel(); runSearch(0)" /> 僅限有標註日期
            </label>
            <select id="resSortBy" style="width:auto;" onchange="updateDateSortToggleLabel(); onOfflineSortChange()">
              <option value="default" selected>排序：預設（北至南 → 最新日期 → 學制高至低 → 信效度）</option>
              <option value="score">排序：關聯度最高（同分依預設規則）</option>
              <option value="confidence">排序：🛡️ 資料信效度 高 → 低</option>
              <option value="date_desc">排序：📅 公告日期 最新 → 最舊</option>
              <option value="date_asc">排序：📅 公告日期 最舊 → 最新</option>
              <option value="city">排序：🏫 縣市由北至南／校名</option>
            </select>
          </div>
        </div>
      </div>

      <!-- 進階設定折疊按鈕（學期 115-2 嚴格・信效度／分層・PDF 檢索預設收納，有需要再打開） -->
      <div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--border);display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;">
        <button type="button" class="btn" id="advSettingsToggleBtn" onclick="toggleAdvancedSettings()">⚙️ 進階設定（目前：115-2 嚴格・信效度・分層・PDF 檢索） ▾</button>
        <button type="button" class="btn" onclick="resetFilters()">↺ 重設條件</button>
      </div>

      <div id="advancedSettingsPanel" class="adv-panel hidden">
        <div class="adv-grid">
          <div>
            <label class="ft" for="semInput">學期別（例：115-2、115-1、115）</label>
            <input id="semInput" type="text" value="115-2" placeholder="輸入 115-2 或留空不限" oninput="updateAdvToggleLabel(); scheduleSearch()" />
            <div style="font-size:11px;color:var(--muted);margin-top:4px;">判定原則：公告／考試日 4~9 月＝上學期（含全學年至 7/31），12~3 月＝下學期</div>
            <label style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);margin-top:4px;cursor:pointer;">
              <input id="strictSem" type="checkbox" checked onchange="updateAdvToggleLabel(); runSearch(0)" /> 嚴格篩選（僅限明確標註或符合公告／考試月份）
            </label>
          </div>
          <div style="display:flex;flex-direction:column;justify-content:space-between;">
            <label class="ft">資料信效度與進階顯示</label>
            <select id="minConfSel" onchange="runSearch(0)" style="margin-bottom:5px;">
              <option value="">信效度：不限（A+B+C）</option>
              <option value="B">信效度：中高以上（A+B 級）</option>
              <option value="A">信效度：僅高信度（A 級 ≥80分）</option>
            </select>
            <select id="freshTierSel" onchange="runSearch(0)" style="margin-bottom:5px;" title="所有歷史資料皆完整保留並自動升級，可隨時一鍵切回歷史封存">
              <option value="current" selected>🟢 現行＋近期（預設優先現行）</option>
              <option value="active">⚡ 僅看現行</option>
              <option value="all">📦 全部（含歷史封存）</option>
              <option value="archive">📦 僅看歷史封存</option>
            </select>
            <label style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);cursor:pointer;margin-top:3px;">
              <input id="incRes" type="checkbox" onchange="runSearch(0)" /> 包含已放榜／錄取名單公告
            </label>
            <label style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);cursor:pointer;margin-top:3px;">
              <input id="excKinder" type="checkbox" checked onchange="runSearch(0)" /> 排除純附設幼兒園公告
            </label>
            <label style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);cursor:pointer;margin-top:3px;" title="勾選後會隱藏已與同校放榜／錄取名單核對確認招滿的缺額">
              <input id="excFilled" type="checkbox" onchange="runSearch(0)" /> 排除已招滿公告（放榜核對已補滿者）
            </label>
            <label style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);cursor:pointer;margin-top:3px;" title="預設關閉；勾選後會顯示資料信效度分數、跨版本升級標記與條件匹配分數">
              <input id="showDevInfo" type="checkbox" onchange="toggleDevInfoMode()" /> 🛠️ 顯示開發者資訊（信效度分數・升級標記・條件匹配分）
            </label>
          </div>
        </div>

        <!-- 步驟三（選用・手動啟用）：篩選後手動啟動 PDF 簡章內文檢索 -->
        <div class="pdf-card" id="pdfOfflineCard" style="margin-top:12px;margin-bottom:0;">
          <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;">
            <div>
              <strong style="color:#9333ea;">📑 步驟三（選用・手動啟用）：PDF 簡章內文檢索（針對目前篩選結果）</strong>
              <div style="font-size:12px;color:var(--muted);margin-top:2px;">一般篩選僅比對標題與網頁內文；完成上方篩選後，按下下方按鈕才會進一步比對簡章 PDF 內文並高亮摘錄。</div>
            </div>
            <span class="pill" id="pdfOfflineBadge" style="border-color:#9333ea;color:#9333ea;">未啟用（待手動啟動）</span>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:8px;">
            <input id="pdfOfflineInput" type="text" placeholder="輸入要在 PDF 簡章中檢索的科別／關鍵字（留空則沿用上方科別與關鍵字）..." style="flex:1;min-width:240px;" />
            <button class="qbtn" onclick="setPdfOffline('表藝')">表藝</button>
            <button class="qbtn" onclick="setPdfOffline('視藝')">視藝</button>
            <button class="qbtn" onclick="setPdfOffline('音樂')">音樂</button>
            <button class="btn btn-arts" id="btnRunPdfOffline" onclick="runPdfOfflineSearch()">📑 手動啟動 PDF 內文檢索</button>
            <button class="btn hidden" id="btnClearPdfOffline" onclick="clearPdfOfflineSearch()">✖ 結束 PDF 檢索</button>
          </div>
        </div>
      </div>

      <div class="actions">
        <div id="resMeta" style="font-size:13px;font-weight:700;">準備中...</div>
        <div class="pager-controls" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <select id="resBatchSize" style="width:auto;" onchange="renderSearchSlice(0, false)">
            <option value="25">每批 25 筆</option>
            <option value="30" selected>每批 30 筆</option>
            <option value="50">每批 50 筆</option>
            <option value="100">每批 100 筆</option>
          </select>
          <button class="btn" id="resPrev" onclick="pageSearch(-1)">⬅ 上一頁</button>
          <span id="resPage" style="font-size:12px;color:var(--muted);"></span>
          <button class="btn" id="resNext" onclick="pageSearch(1)">下一頁 ➡</button>
        </div>
      </div>
    </div>

    <div class="card table-card-wrap" style="padding:0;overflow:hidden;">
      <div class="table-wrap">
        <table class="card-table ann-card-table">
          <thead>
            <tr>
              <th style="width:46px">#</th>
              <th style="width:115px">縣市／級別</th>
              <th style="width:165px">學校名稱</th>
              <th style="width:120px">類別／學期</th>
              <th>公告標題、公告連結與學校官網</th>
              <th class="col-score" style="width:82px" title="條件匹配總分（開發者參考）：教職類別 30~40 ＋ 學期精準 35 ＋ 科別命中 30~45 ＋ 關鍵字 15 ＋ PDF 命中 8（放榜公告扣 15）">匹配分 ⓘ</th>
            </tr>
          </thead>
          <tbody id="resTbody"></tbody>
        </table>
      </div>
      <div id="resMoreWrap" class="hidden" style="text-align:center;padding:12px;">
        <button class="btn btn-primary" id="resMoreBtn" onclick="loadMoreSearch()">⬇️ 繼續載入下一批結果</button>
      </div>
    </div>
  </section>

  <!-- TAB 2: ALL 3,891 SCHOOLS -->
  <section id="tab-schools" class="hidden">
    <div class="card">
      <div class="grid">
        <div>
          <label class="ft" for="sCity">縣市篩選</label>
          <select id="sCity" onchange="runSchoolDir(0)"><option value="">全台灣 22 縣市</option></select>
        </div>
        <div>
          <label class="ft" for="sLvl">學校級別</label>
          <select id="sLvl" onchange="runSchoolDir(0)">
            <option value="">全部級別</option>
            <option value="高中">高中</option>
            <option value="高職">高職</option>
            <option value="國中">國中</option>
            <option value="國小">國小</option>
            <option value="特教">特教學校</option>
          </select>
        </div>
        <div>
          <label class="ft" for="sOwn">公私立</label>
          <select id="sOwn" onchange="runSchoolDir(0)">
            <option value="全部">公私立全部</option>
            <option value="公立">公立</option>
            <option value="私立">私立</option>
          </select>
        </div>
        <div>
          <label class="ft" for="sKw">校名或代碼搜尋</label>
          <input id="sKw" type="text" placeholder="輸入校名或代碼..." oninput="runSchoolDir(0)" />
        </div>
      </div>
      <div class="actions">
        <div id="dirMeta" style="font-size:13px;font-weight:700;">載入中...</div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <button class="btn btn-primary" onclick="downloadListTxt()">⬇ 下載 list.txt（全部 3,901 校）</button>
          <button class="btn" id="dirPrev" onclick="pageDir(-1)">⬅ 上一頁</button>
          <span id="dirPage" style="font-size:12px;color:var(--muted);"></span>
          <button class="btn" id="dirNext" onclick="pageDir(1)">下一頁 ➡</button>
        </div>
      </div>
    </div>

    <div class="card" style="padding:0;overflow:hidden;">
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th style="width:76px">代碼</th>
              <th style="width:82px">縣市</th>
              <th style="width:110px">級別</th>
              <th style="width:62px">公私立</th>
              <th style="width:210px">學校名稱</th>
              <th>官方網站網址</th>
            </tr>
          </thead>
          <tbody id="dirTbody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TAB 3: PORTALS & STATS -->
  <section id="tab-portals" class="hidden">
    <div class="kpi-grid" id="kpiGrid"></div>
    <div class="card">
      <div style="font-weight:700;margin-bottom:8px;">🌐 全國與各縣市官方教師甄選公告入口網（點擊直接開啟最新招考頁）</div>
      <div class="portal-grid">
        <div class="portal-card"><strong>教育部國教署 國中小代理代課平臺</strong><div class="sub-info">全國國中小代理、代課、兼任、正式(獨招)</div><div style="margin-top:4px;"><a href="https://hr.k12ea.gov.tw/ptst/JobVacancy/Index" target="_blank" rel="noopener">hr.k12ea.gov.tw/ptst/JobVacancy/Index ↗</a></div></div>
        <div class="portal-card"><strong>教育部 全國高級中等以下學校教師選聘網（新版網址）</strong><div class="sub-info">全國高中職及國中小專任獨招、代理代課（原 tsn.moe.edu.tw 已遷移）</div><div style="margin-top:4px;"><a href="https://personnel.k12ea.gov.tw/tsn/" target="_blank" rel="noopener">personnel.k12ea.gov.tw/tsn/ ↗</a></div></div>
        <div class="portal-card"><strong>國北教大師培處 教師職缺彙整</strong><div class="sub-info">雙北及全台公私立學校代理／代課／專任甄選彙整</div><div style="margin-top:4px;"><a href="https://ote.ntue.edu.tw/p/412-1008-4643.php?Lang=zh-tw" target="_blank" rel="noopener">ote.ntue.edu.tw (教師職缺) ↗</a></div></div>
        <div class="portal-card"><strong>臺中市政府教育局 甄選介聘公告</strong><div class="sub-info">臺中市公私立高中職國中小</div><div style="margin-top:4px;"><a href="https://www.tc.edu.tw/page/6ea0d0a0-c3e7-4485-9925-ac95271ad618?doc_term=%E7%94%84%E9%81%B8%E4%BB%8B%E8%81%98" target="_blank" rel="noopener">www.tc.edu.tw (甄選介聘) ↗</a></div></div>
        <div class="portal-card"><strong>臺南市代課人力銀行 (104.tn.edu.tw)</strong><div class="sub-info">臺南市公私立高中職國中小待聘職缺</div><div style="margin-top:4px;"><a href="https://104.tn.edu.tw/Jlist.aspx" target="_blank" rel="noopener">104.tn.edu.tw/Jlist.aspx ↗</a></div></div>
        <div class="portal-card"><strong>新竹市教育網 教師甄選公告</strong><div class="sub-info">新竹市國小／中學代課與代理教師</div><div style="margin-top:4px;"><a href="https://www.hc.edu.tw/job/" target="_blank" rel="noopener">www.hc.edu.tw/job/ ↗</a></div></div>
        <div class="portal-card"><strong>彰化縣甄選介聘天地</strong><div class="sub-info">彰化縣國小／國中自辦代理代課甄選</div><div style="margin-top:4px;"><a href="https://volunteer.chc.edu.tw/boe/" target="_blank" rel="noopener">volunteer.chc.edu.tw/boe/ ↗</a></div></div>
        <div class="portal-card"><strong>花蓮縣政府教育處 學校公告</strong><div class="sub-info">花蓮縣國中小學校代理代課公告</div><div style="margin-top:4px;"><a href="https://news.hlc.edu.tw/modules/news/index.php?page=school" target="_blank" rel="noopener">news.hlc.edu.tw ↗</a></div></div>
        <div class="portal-card"><strong>嘉義縣教育資訊網（人事選聘）</strong><div class="sub-info">嘉義縣學校最新教師甄選公告</div><div style="margin-top:4px;"><a href="https://www.cyc.edu.tw/modules/tadnews/index.php?ncsn=4" target="_blank" rel="noopener">www.cyc.edu.tw (人事選聘) ↗</a></div></div>
        <div class="portal-card"><strong>新北市政府教育局 電子公告區</strong><div class="sub-info">新北市 343 校甄(遴)選公告（開放 JSON API＋完整內文）</div><div style="margin-top:4px;"><a href="https://esa.ntpc.edu.tw/module/elec-bulletin/module/elec-bulletin/ap/newsp" target="_blank" rel="noopener">esa.ntpc.edu.tw (電子公告) ↗</a></div></div>
        <div class="portal-card"><strong>高雄市政府教育局 甄選公告網</strong><div class="sub-info">高雄市各級學校代理代課招考公告</div><div style="margin-top:4px;"><a href="https://employ.kh.edu.tw/" target="_blank" rel="noopener">employ.kh.edu.tw ↗</a></div></div>
        <div class="portal-card"><strong>南投縣政府教育處 校園徵才</strong><div class="sub-info">南投縣國中小代理／代課教師甄選公告</div><div style="margin-top:4px;"><a href="https://sso.ntct.edu.tw/Bulletin/boardone.aspx?CLASSID=4" target="_blank" rel="noopener">sso.ntct.edu.tw (校園徵才) ↗</a></div></div>
        <div class="portal-card"><strong>宜蘭縣政府教育處 公告系統</strong><div class="sub-info">宜蘭縣各級學校介聘甄選與代課公告</div><div style="margin-top:4px;"><a href="https://ilcmain.ilc.edu.tw/" target="_blank" rel="noopener">ilcmain.ilc.edu.tw ↗</a></div></div>
        <div class="portal-card"><strong>臺東縣政府教育處 各校甄選公告</strong><div class="sub-info">臺東縣各校教師甄選公告</div><div style="margin-top:4px;"><a href="https://portal.boe.ttct.edu.tw/bulletin/public_exam.php" target="_blank" rel="noopener">portal.boe.ttct.edu.tw ↗</a></div></div>
        <div class="portal-card"><strong>嘉義市政府教育處 教師甄選專區</strong><div class="sub-info">嘉義市公私立學校教師甄選公告</div><div style="margin-top:4px;"><a href="https://edu.chiayi.gov.tw/News.aspx?n=4526&sms=12194&_CSN=0" target="_blank" rel="noopener">edu.chiayi.gov.tw ↗</a></div></div>
        <div class="portal-card"><strong>苗栗縣政府教育處 教師甄選</strong><div class="sub-info">苗栗縣學校代理代課甄選公告</div><div style="margin-top:4px;"><a href="https://www.mlc.edu.tw/System/main/News/Index.php?MainCateID=10" target="_blank" rel="noopener">www.mlc.edu.tw ↗</a></div></div>
        <div class="portal-card"><strong>連江縣政府教育處 教師甄選介聘</strong><div class="sub-info">馬祖各級學校教師甄選公告</div><div style="margin-top:4px;"><a href="https://www.matsu.edu.tw/Publish.aspx?cnid=38" target="_blank" rel="noopener">www.matsu.edu.tw ↗</a></div></div>
      </div>
    </div>
    <div class="card">
      <div style="font-weight:700;margin-bottom:8px;">📊 全台 22 縣市公私立學校與預爬有效公告統計</div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>縣市</th>
              <th style="text-align:right">總校數</th>
              <th style="text-align:right">公立</th>
              <th style="text-align:right">私立</th>
              <th style="text-align:right">高中</th>
              <th style="text-align:right">高職</th>
              <th style="text-align:right">國中</th>
              <th style="text-align:right">國小</th>
              <th style="text-align:right">預爬招考中公告</th>
            </tr>
          </thead>
          <tbody id="cityStatTbody"></tbody>
        </table>
      </div>
    </div>
  </section>
</div>

<script>
const SCHOOLS_GZ_B64 = "__SCHOOLS_GZ__";
const ANNS_GZ_B64 = "__ANNS_GZ__";
const SUMMARY = __SUMMARY_JSON__;

const CURRICULUM_GROUPS = __CURRICULUM_GROUPS__;
const SUBJECT_SYNONYMS = __SUBJECT_SYNONYMS__;

const LEVELS = ["國小","國中","高中","高職","特教"];
const TYPES = [
  {val:"代理", label:"代理教師"},
  {val:"代課", label:"代課教師"},
  {val:"兼課", label:"兼課(兼任)"},
  {val:"獨招", label:"正式(獨招)"}
];

let ALL_SCHOOLS = [];
let ALL_ANNS = [];
let FILTERED_ANNS = [];
let FILTERED_SCHOOLS = [];
let RES_OFFSET = 0;
let DIR_OFFSET = 0;
const PAGE_SIZE = 60;

const DEFAULT_LEVELS = ["國小","國中","高中","高職","特教"];
const selLevels = new Set(DEFAULT_LEVELS);
const selTypes = new Set(["代理","代課","兼課","獨招"]);

function esc(s) {
  return String(s || "").replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}

async function decompressB64Json(b64) {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  const text = await new Response(stream).text();
  return JSON.parse(text);
}

const DOMAIN_BEFORE_PAREN_RE = /(?:綜合活動|健康與體育|健體|自然與生活科技|自然科學|社會|科技|藝術與人文|藝術|語文|數學|生活)(?:領域)?(?=\s*[（(])/g;
const NON_SUBJECT_NOISE_RE = /(?:輔導室|輔導處|輔導組|輔導團|課後輔導|課業輔導|學習輔導|生活輔導|補救教學輔導|資訊組|資訊群組|資訊網|資訊公開|資訊安全|資訊中心|網站資訊|最新資訊|聯絡資訊|報名資訊|相關資訊|本站資訊|行政資訊|教育資訊|地理位置|地理環境|交通位置|體育組|體育館|體育場|健康中心|健康教育中心|健康聲明|健康檢查|健康管理|身心健康|心理健康|物理治療(?:師)?|歷史沿革|歷史紀錄|瀏覽歷史|歷史博物館|自然人憑證|大自然|美術館|音樂廳|音樂會|音樂節|音樂劇|音樂比賽|音樂競賽|管樂團|管樂隊|國樂團|弦樂團|藝起進\s*劇場|(?:音樂|美術|表藝|表演藝術|視聽|理化|生物|電腦|資訊|家政|生活科技|專科)教室|公民營(?:機構|企業|事業)?|現代公民|數位公民|世界公民|公民素養|好公民)/g;

function prepareTextForSubjectMatch(text) {
  if (!text) return "";
  return String(text).replace(DOMAIN_BEFORE_PAREN_RE, "").replace(NON_SUBJECT_NOISE_RE, " ");
}

function expandSubject(s) {
  s = s.trim();
  if (!s) return [];
  if (SUBJECT_SYNONYMS[s]) return SUBJECT_SYNONYMS[s];
  const broad = new Set(["自然","社會","普通","藝術","藝能科","綜合活動","健體","科技"]);
  for (const [k, arr] of Object.entries(SUBJECT_SYNONYMS)) {
    if (broad.has(k)) continue;
    if (arr.includes(s)) return [k, ...arr];
  }
  return [s];
}

function parseSemSpec(s) {
  s = (s || "").trim().replace(/[－—]/g, "-").replace(/\s+/g, "");
  if (!s) return null;
  let m = s.match(/^(\d{2,3})[-_\/]?([12上下])$/);
  if (m) return {yr: m[1], term: (m[2] === "1" || m[2] === "上") ? "1" : "2"};
  m = s.match(/^(\d{2,3})學?年?度?$/);
  if (m) return {yr: m[1], term: null};
  return {raw: s};
}

function extractPubDateJS(dateStr, titleStr) {
  const sources = [dateStr || "", (titleStr || "").slice(0, 40)];
  for (const src of sources) {
    if (!src) continue;
    let m = src.match(/(20[12]\d)[\/\-\.年](\d{1,2})[\/\-\.月](\d{1,2})/);
    if (m) return {y: parseInt(m[1], 10) - 1911, mo: parseInt(m[2], 10), d: parseInt(m[3], 10)};
    m = src.match(/(?:^|[^\d])(1\d{2})[\/\-\.年](\d{1,2})[\/\-\.月](\d{1,2})/);
    if (m) return {y: parseInt(m[1], 10), mo: parseInt(m[2], 10), d: parseInt(m[3], 10)};
  }
  return null;
}

function matchSemester(semsArr, spec, strict, dateStr, titleStr) {
  if (!spec) return {ok: true, mode: "", score: 10};
  if (spec.raw) {
    const ok = semsArr.some(x => x.includes(spec.raw));
    return {ok, mode: ok ? "exact" : "", score: ok ? 25 : 0};
  }
  // 依公告／考試月份判定上下學期：12~3 月＝下學期、4~9 月＝上學期（含全學年至 7/31）、10~11 月預設上學期
  const effSems = [...semsArr];
  const hasExplicit = effSems.some(x => /^\d{2,3}-[12]$/.test(x));
  if (!hasExplicit) {
    const pub = extractPubDateJS(dateStr, titleStr);
    if (pub) {
      const hasPrevYr = effSems.some(x => x.includes(String(pub.y - 1)));
      const hasCurYr = effSems.some(x => x.includes(String(pub.y)));
      if (pub.mo === 12 && (!effSems.length || hasCurYr)) effSems.push(`${pub.y}-2`);
      else if (pub.mo >= 1 && pub.mo <= 3 && (!effSems.length || hasPrevYr)) effSems.push(`${pub.y - 1}-2`);
      else if (pub.mo >= 4 && pub.mo <= 11 && (!effSems.length || hasCurYr)) effSems.push(`${pub.y}-1`);
    }
  }
  const exactTag = spec.term ? `${spec.yr}-${spec.term}` : null;
  if (exactTag && effSems.includes(exactTag)) return {ok: true, mode: "exact", score: 35};
  if (exactTag && effSems.some(x => x.startsWith(spec.yr + "-") && x !== exactTag)) return {ok: false, mode: "", score: 0};
  if (!strict && effSems.some(x => x.includes(spec.yr))) return {ok: true, mode: "year_compatible", score: 20};
  if (!spec.term && effSems.some(x => x.includes(spec.yr))) return {ok: true, mode: "exact", score: 30};
  return {ok: false, mode: "", score: 0};
}

function renderChips() {
  document.getElementById("levelChips").innerHTML = LEVELS.map(l =>
    `<span class="chip ${selLevels.has(l) ? 'on' : ''}" onclick="toggleChip('L','${l}')">${l}</span>`
  ).join("");
  document.getElementById("typeChips").innerHTML = TYPES.map(t =>
    `<span class="chip ${selTypes.has(t.val) ? 'on' : ''}" onclick="toggleChip('T','${t.val}')">${t.label}</span>`
  ).join("");
}

function toggleChip(kind, val) {
  const set = kind === "L" ? selLevels : selTypes;
  if (set.has(val)) set.delete(val); else set.add(val);
  renderChips();
  runSearch(0);
}

function setSubj(val) {
  document.getElementById("subjInput").value = val;
  syncSubjectPicker("subjPickerMain", "subjInput");
  runSearch(0);
}

const _SUBJ_PICKER_MODES = {};
const _SUBJ_PICKER_COLLAPSED = {};
const _SUBJ_PICKER_META = {};

function _parseSubjList(raw) {
  return String(raw || "").trim().split(/[\s,，、;；]+/).filter(Boolean);
}

function setSubjectPickerMode(containerId, mode) {
  _SUBJ_PICKER_MODES[containerId] = (mode === "vocational" || mode === "special") ? mode : "general";
  _SUBJ_PICKER_COLLAPSED[containerId] = false;
  const meta = _SUBJ_PICKER_META[containerId];
  if (meta) buildSubjectPicker(containerId, meta.inputId, meta.onChange);
}

function toggleSubjectPickerBody(containerId) {
  _SUBJ_PICKER_COLLAPSED[containerId] = !_SUBJ_PICKER_COLLAPSED[containerId];
  const meta = _SUBJ_PICKER_META[containerId];
  if (meta) buildSubjectPicker(containerId, meta.inputId, meta.onChange);
}

function syncSubjectPicker(containerId, inputId) {
  const box = document.getElementById(containerId);
  const inp = document.getElementById(inputId);
  if (!box || !inp) return;
  const set = new Set(_parseSubjList(inp.value));
  box.querySelectorAll(".chip[data-subj]").forEach(ch => {
    ch.classList.toggle("on", set.has(ch.dataset.subj));
  });
  const cntEl = box.querySelector(".subj-sel-cnt");
  if (cntEl) {
    cntEl.textContent = set.size ? `已選 ${set.size} 科` : "可複選或手動輸入";
  }
}

function toggleSubjectPickerVal(containerId, val) {
  const meta = _SUBJ_PICKER_META[containerId];
  if (!meta) return;
  const inp = document.getElementById(meta.inputId);
  if (!inp) return;
  const parts = _parseSubjList(inp.value);
  const idx = parts.indexOf(val);
  if (idx === -1) parts.push(val);
  else parts.splice(idx, 1);
  inp.value = parts.join(" ");
  syncSubjectPicker(containerId, meta.inputId);
  if (typeof meta.onChange === "function") meta.onChange();
}

function clearSubjectPicker(containerId) {
  const meta = _SUBJ_PICKER_META[containerId];
  if (!meta) return;
  const inp = document.getElementById(meta.inputId);
  if (!inp) return;
  inp.value = "";
  syncSubjectPicker(containerId, meta.inputId);
  if (typeof meta.onChange === "function") meta.onChange();
}

function buildSubjectPicker(containerId, inputId, onChange) {
  const box = document.getElementById(containerId);
  if (!box) return;
  _SUBJ_PICKER_META[containerId] = { inputId, onChange };
  const rawMode = _SUBJ_PICKER_MODES[containerId];
  const mode = (rawMode === "vocational" || rawMode === "special") ? rawMode : "general";
  const collapsed = !!_SUBJ_PICKER_COLLAPSED[containerId];
  const groups = CURRICULUM_GROUPS.filter(g => {
    if (mode === "special") return g.id === "common_sped";
    if (mode === "vocational") return g.category === "vocational";
    return g.category === "general" && g.id !== "common_sped";
  });
  box.innerHTML = `
    <div class="subj-picker-head">
      <div class="subj-cat-tabs">
        <button type="button" class="subj-cat-btn ${mode === "general" ? "active" : ""}" onclick="setSubjectPickerMode('${containerId}','general')">📚 八大領域</button>
        <button type="button" class="subj-cat-btn ${mode === "special" ? "active" : ""}" onclick="setSubjectPickerMode('${containerId}','special')">🌱 特殊分類</button>
        <button type="button" class="subj-cat-btn ${mode === "vocational" ? "active" : ""}" onclick="setSubjectPickerMode('${containerId}','vocational')">🔧 技職 15 群科</button>
      </div>
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
        <span class="subj-sel-cnt" style="font-size:11.5px;color:var(--muted);">可複選或手動輸入</span>
        <button type="button" class="subj-cat-btn" onclick="toggleSubjectPickerBody('${containerId}')">${collapsed ? "🔽 展開按鈕" : "🔼 收合按鈕"}</button>
        <button type="button" class="subj-cat-btn" onclick="clearSubjectPicker('${containerId}')">✖ 清除科別</button>
      </div>
    </div>
    <div class="subj-domain-list${collapsed ? " hidden" : ""}">
      ${groups.map(g => `
        <div class="subj-domain-row">
          <div class="subj-domain-lbl">${g.icon} ${esc(g.name)}</div>
          <div class="subj-domain-chips">
            ${g.items.map(it => `<span class="chip" data-subj="${esc(it.val)}" onclick="toggleSubjectPickerVal('${containerId}','${esc(it.val)}')">${esc(it.label)}</span>`).join("")}
          </div>
        </div>
      `).join("")}
    </div>`;
  syncSubjectPicker(containerId, inputId);
}

function updateDateSortToggleLabel() {
  const btn = document.getElementById("dateSortToggleBtn");
  const panel = document.getElementById("dateSortPanel");
  if (!btn || !panel) return;
  const open = !panel.classList.contains("hidden");
  const df = (document.getElementById("dateFrom")?.value || "").trim();
  const dt = (document.getElementById("dateTo")?.value || "").trim();
  const onlyD = !!document.getElementById("onlyWithDate")?.checked;
  const activeChip = document.querySelector("#dateQuickChips .chip.on");
  let dateLbl = "不限日期";
  if (activeChip && activeChip.dataset.days) dateLbl = `近 ${activeChip.dataset.days} 天`;
  else if (df || dt) dateLbl = `${df || "起"}～${dt || "今"}`;
  else if (onlyD) dateLbl = "僅限有日期";
  const sortMap = {
    default: "預設排序",
    score: "關聯度",
    confidence: "信效度高→低",
    date_desc: "日期新→舊",
    date_asc: "日期舊→新",
    city: "縣市北→南"
  };
  const sortLbl = sortMap[document.getElementById("resSortBy")?.value || "default"] || "預設排序";
  btn.textContent = open
    ? `🔼 收合公告日期篩選與結果排列（${dateLbl}・${sortLbl}）`
    : `7. 📅 公告日期篩選與結果排列（目前：${dateLbl}・${sortLbl}） ▾`;
}

function toggleDateSortPanel() {
  const panel = document.getElementById("dateSortPanel");
  if (!panel) return;
  panel.classList.toggle("hidden");
  updateDateSortToggleLabel();
}

function updateAdvToggleLabel() {
  const btn = document.getElementById("advSettingsToggleBtn");
  const panel = document.getElementById("advancedSettingsPanel");
  if (!btn || !panel) return;
  const open = !panel.classList.contains("hidden");
  const sem = (document.getElementById("semInput")?.value || "").trim() || "不限學期";
  const strict = !!document.getElementById("strictSem")?.checked;
  const semLabel = sem === "不限學期" ? "不限學期" : `${sem}${strict ? " 嚴格" : ""}`;
  btn.textContent = open
    ? `🔼 收合進階設定（目前：${semLabel}）`
    : `⚙️ 進階設定（目前：${semLabel}・信效度・分層・PDF 檢索） ▾`;
}

function toggleAdvancedSettings() {
  const panel = document.getElementById("advancedSettingsPanel");
  if (!panel) return;
  panel.classList.toggle("hidden");
  updateAdvToggleLabel();
}

buildSubjectPicker("subjPickerMain", "subjInput", () => runSearch(0));
updateDateSortToggleLabel();
updateAdvToggleLabel();

function fmtDateIso(dt) {
  const y = dt.getFullYear();
  const m = String(dt.getMonth() + 1).padStart(2, "0");
  const d = String(dt.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function daysAgoIso(days) {
  const dt = new Date();
  dt.setDate(dt.getDate() - days);
  return fmtDateIso(dt);
}

function applyDatePreset(el, daysStr) {
  document.querySelectorAll("#dateQuickChips .chip").forEach(c => c.classList.remove("on"));
  el.classList.add("on");
  if (!daysStr) {
    document.getElementById("dateFrom").value = "";
    document.getElementById("dateTo").value = "";
  } else {
    document.getElementById("dateFrom").value = daysAgoIso(parseInt(daysStr, 10));
    document.getElementById("dateTo").value = fmtDateIso(new Date());
  }
  updateDateSortToggleLabel();
  runSearch(0);
}

function onCustomDateChange() {
  document.querySelectorAll("#dateQuickChips .chip").forEach(c => c.classList.remove("on"));
  if (!document.getElementById("dateFrom").value && !document.getElementById("dateTo").value) {
    const allChip = document.querySelector('#dateQuickChips .chip[data-days=""]');
    if (allChip) allChip.classList.add("on");
  }
  updateDateSortToggleLabel();
  runSearch(0);
}

function onOfflineSortChange() {
  if (PDF_OFFLINE_ACTIVE) {
    runPdfOfflineSearch();
  } else {
    runSearch(0);
  }
}

const CITY_NORTH_TO_SOUTH = [
  "基隆市", "臺北市", "新北市", "桃園市", "新竹市", "新竹縣", "宜蘭縣",
  "苗栗縣", "臺中市", "彰化縣", "南投縣", "雲林縣",
  "嘉義市", "嘉義縣", "臺南市", "高雄市", "屏東縣",
  "花蓮縣", "臺東縣", "澎湖縣", "金門縣", "連江縣"
];
const CITY_RANK_MAP = Object.fromEntries(CITY_NORTH_TO_SOUTH.map((c, i) => [c, i]));
const LEVEL_RANK_MAP = { "高中": 0, "高職": 1, "國中": 2, "國小": 3, "特教": 4 };

function getCityRank(city) {
  const norm = String(city || "").trim().replace(/^台/, "臺");
  return norm in CITY_RANK_MAP ? CITY_RANK_MAP[norm] : 99;
}

function getLevelRank(levels) {
  if (!Array.isArray(levels) || !levels.length) return 9;
  let best = 9;
  for (const lv of levels) {
    const r = lv in LEVEL_RANK_MAP ? LEVEL_RANK_MAP[lv] : 8;
    if (r < best) best = r;
  }
  return best;
}

function compareDefaultOrder(x, y) {
  const cityDiff = getCityRank(x.city) - getCityRank(y.city);
  if (cityDiff !== 0) return cityDiff;
  const xd = x.date || "", yd = y.date || "";
  if (!!xd !== !!yd) return xd ? -1 : 1;
  if (xd !== yd) return yd.localeCompare(xd);
  const lvlDiff = getLevelRank(x.levels) - getLevelRank(y.levels);
  if (lvlDiff !== 0) return lvlDiff;
  const confDiff = (y.conf_score || 0) - (x.conf_score || 0);
  if (confDiff !== 0) return confDiff;
  const multiDiff = (y.multi_src || 0) - (x.multi_src || 0);
  if (multiDiff !== 0) return multiDiff;
  return (y.score || 0) - (x.score || 0) || (x.school || "").localeCompare(y.school || "");
}

function sortAnnList(arr, sortBy) {
  const out = arr.slice();
  if (sortBy === "default" || !sortBy) {
    out.sort(compareDefaultOrder);
    return out;
  }
  if (sortBy === "confidence") {
    out.sort((x, y) => (y.conf_score || 0) - (x.conf_score || 0) || (y.multi_src || 0) - (x.multi_src || 0) || (y.date || "").localeCompare(x.date || "") || getCityRank(x.city) - getCityRank(y.city) || getLevelRank(x.levels) - getLevelRank(y.levels));
    return out;
  }
  if (sortBy === "date_desc") {
    out.sort((x, y) => {
      const xd = x.date || "", yd = y.date || "";
      if (!!xd !== !!yd) return xd ? -1 : 1;
      if (xd !== yd) return yd.localeCompare(xd);
      return getCityRank(x.city) - getCityRank(y.city) || getLevelRank(x.levels) - getLevelRank(y.levels) || (y.conf_score || 0) - (x.conf_score || 0);
    });
    return out;
  }
  if (sortBy === "date_asc") {
    out.sort((x, y) => {
      const xd = x.date || "", yd = y.date || "";
      if (!!xd !== !!yd) return xd ? -1 : 1;
      if (xd !== yd) return xd.localeCompare(yd);
      return getCityRank(x.city) - getCityRank(y.city) || getLevelRank(x.levels) - getLevelRank(y.levels) || (y.conf_score || 0) - (x.conf_score || 0);
    });
    return out;
  }
  if (sortBy === "city") {
    out.sort((x, y) => getCityRank(x.city) - getCityRank(y.city) || getLevelRank(x.levels) - getLevelRank(y.levels) || (x.school || "").localeCompare(y.school || "") || (y.date || "").localeCompare(x.date || ""));
    return out;
  }
  out.sort((x, y) => (y.score || 0) - (x.score || 0) || compareDefaultOrder(x, y));
  return out;
}

function toggleDevInfoMode() {
  const on = !!document.getElementById("showDevInfo")?.checked;
  document.body.classList.toggle("show-dev-info", on);
}

function resetFilters() {
  selLevels.clear();
  DEFAULT_LEVELS.forEach(l => selLevels.add(l));
  TYPES.forEach(t => selTypes.add(t.val));
  document.getElementById("semInput").value = "115-2";
  document.getElementById("strictSem").checked = true;
  document.getElementById("subjInput").value = "";
  _SUBJ_PICKER_MODES["subjPickerMain"] = "general";
  buildSubjectPicker("subjPickerMain", "subjInput", () => runSearch(0));
  document.getElementById("citySel").value = "";
  document.getElementById("ownSel").value = "全部";
  document.getElementById("kwInput").value = "";
  document.getElementById("minConfSel").value = "";
  document.getElementById("freshTierSel").value = "current";
  document.getElementById("incRes").checked = false;
  document.getElementById("excKinder").checked = true;
  const excFilledCb = document.getElementById("excFilled");
  if (excFilledCb) excFilledCb.checked = false;
  const devCb = document.getElementById("showDevInfo");
  if (devCb) devCb.checked = false;
  toggleDevInfoMode();
  document.getElementById("dateFrom").value = "";
  document.getElementById("dateTo").value = "";
  document.getElementById("onlyWithDate").checked = false;
  document.getElementById("resSortBy").value = "default";
  document.querySelectorAll("#dateQuickChips .chip").forEach(c => c.classList.remove("on"));
  const allChip = document.querySelector('#dateQuickChips .chip[data-days=""]');
  if (allChip) allChip.classList.add("on");
  document.getElementById("pdfOfflineInput").value = "";
  updateDateSortToggleLabel();
  updateAdvToggleLabel();
  renderChips();
  runSearch(0);
}

let ALL_OFFSET = 0;

function renderFilledBadge(a) {
  if (!a.filled_status) return "";
  const subjs = (a.filled_subjects || []).filter(Boolean);
  const tip = `已與同校放榜公告交叉核對：${a.filled_by_title || "錄取名單"}${a.filled_by_date ? "（" + a.filled_by_date + "）" : ""}`;
  if (a.filled_status === "filled") {
    const lbl = subjs.length && subjs.length <= 2 ? `🔒 已招滿（${esc(subjs.join("、"))}）` : "🔒 已招滿";
    return `<span class="tag tag-filled" title="${esc(tip)}">${lbl}</span>`;
  }
  if (a.filled_status === "partial") {
    const lbl = subjs.length ? `⚠️ 部分已招滿（${esc(subjs.slice(0, 3).join("、"))}）` : "⚠️ 部分已招滿";
    return `<span class="tag tag-partial" title="${esc(tip)}">${lbl}</span>`;
  }
  return "";
}

function renderFilledProofHtml(a) {
  if (!a.filled_status) return "";
  const dt = a.filled_by_date ? `（${esc(a.filled_by_date)}）` : "";
  const ttl = esc((a.filled_by_title || "同校放榜／錄取名單").slice(0, 60));
  if (a.filled_by_url) {
    return `<div class="filled-proof">📋 核對放榜公告${dt}：<a href="${esc(a.filled_by_url)}" target="_blank" rel="noopener">${ttl} ↗</a></div>`;
  }
  return `<div class="filled-proof">📋 核對放榜公告${dt}：${ttl}</div>`;
}

function renderTrustBadges(a) {
  const g = (a.conf_grade || "").toUpperCase();
  const sc = a.conf_score || 0;
  let out = "";
  if (g === "A") out += `<span class="tag tag-dev tag-grade-a" title="高信度 ${sc}/100 分（開發者資訊）">🛡️ A級 ${sc}分</span>`;
  else if (g === "B") out += `<span class="tag tag-dev tag-grade-b" title="中信度 ${sc}/100 分（開發者資訊）">✓ B級 ${sc}分</span>`;
  else if (g === "C") out += `<span class="tag tag-dev tag-grade-c" title="待核對 ${sc}/100 分（開發者資訊）">⚠ C級 ${sc}分</span>`;
  if ((a.multi_src || 0) >= 2) out += `<span class="tag tag-multi" title="跨來源比對確認">🔗 跨來源×${a.multi_src}</span>`;
  if (a.freshness === "active") out += '<span class="tag" style="border-color:rgba(16,185,129,0.4);color:var(--ok);background:rgba(16,185,129,0.1);">🟢 現行</span>';
  else if (a.freshness === "recent") out += '<span class="tag" style="border-color:rgba(245,158,11,0.4);color:var(--warn);background:rgba(245,158,11,0.1);">🟡 近期</span>';
  else if (a.freshness === "archive") out += '<span class="tag tag-archive">📦 歷史封存</span>';
  if (a.origin_ver && a.upgraded_by && a.origin_ver !== a.upgraded_by) {
    out += `<span class="tag tag-dev tag-upgrade" style="border-color:rgba(59,130,246,0.35);color:var(--primary);background:rgba(59,130,246,0.08);" title="原始收錄版本：${esc(a.origin_ver)} → 已由 ${esc(a.upgraded_by)} 無損升級重算">⬆️ 自${esc(a.origin_ver)}升級</span>`;
  }
  return out;
}

function renderLinksHtml(a) {
  const atts = Array.isArray(a.atts) ? a.atts.slice() : [];
  const uLow = (a.url || "").toLowerCase().split("?")[0];
  const isFileOnly = /\.(pdf|docx?|odt|xlsx?|zip)$/.test(uLow);
  let pageLine = "";
  if (isFileOnly) {
    const fb = a.school_url || a.url;
    pageLine = fb
      ? `<div class="link-act-item link-act-primary"><a href="${esc(fb)}" target="_blank" rel="noopener" title="${esc(fb)}"><span class="link-url-full">📄 公告來源頁：${esc(fb)}</span><span class="link-btn-lbl">📄 查看公告來源 ↗</span></a></div>`
      : "";
    if (a.url && !atts.some(x => x[1] === a.url)) {
      atts.unshift([(a.title || "簡章附檔").slice(0, 80), a.url]);
    }
  } else if (a.url) {
    pageLine = `<div class="link-act-item link-act-primary"><a href="${esc(a.url)}" target="_blank" rel="noopener" title="${esc(a.url)}"><span class="link-url-full">📄 公告內文網址：${esc(a.url)}</span><span class="link-btn-lbl">📄 查看公告內文 ↗</span></a></div>`;
  }
  const schoolLine = a.school_url
    ? `<div class="link-act-item link-act-school"><a href="${esc(a.school_url)}" target="_blank" rel="noopener" title="${esc(a.school_url)}"><span class="link-url-full">🏫 學校官網：${esc(a.school_url)}</span><span class="link-btn-lbl">🏫 學校官網 ↗</span></a></div>`
    : "";
  const actionsWrap = (pageLine || schoolLine)
    ? `<div class="link-actions">${pageLine}${schoolLine}</div>`
    : "";
  const attHtml = atts.length
    ? `<div class="att-list"><span style="font-size:11px;color:var(--muted);align-self:center;">📎 附檔：</span>${atts.map(x => `<a class="att-pill" href="${esc(x[1])}" target="_blank" rel="noopener" title="${esc(x[0])}">📎 ${esc(x[0] || "下載附檔")} ↗</a>`).join("")}</div>`
    : "";
  return actionsWrap + attHtml;
}

function renderDateBadge(a) {
  return a.date
    ? `<div class="date-wrap"><span class="tag tag-date">📅 ${esc(a.date)}</span></div>`
    : `<div class="date-wrap" style="font-size:11px;color:var(--muted);">${esc(a.src || "未標日期")}</div>`;
}

function renderAllPool(offset) {
  ALL_OFFSET = Math.max(0, offset);
  const kw = (document.getElementById("allQuickKw").value || "").trim().toLowerCase();
  const dr = (document.getElementById("allDateRange") || {}).value || "";
  const sortBy = (document.getElementById("allSortBy") || {}).value || "default";
  const df = (dr && dr !== "dated") ? daysAgoIso(parseInt(dr, 10)) : "";
  const dt = (dr && dr !== "dated") ? fmtDateIso(new Date()) : "";

  let list = ALL_ANNS.filter(a => {
    if (kw && !(a.city + " " + a.school + " " + a.title).toLowerCase().includes(kw)) return false;
    if (dr === "dated" && !a.date) return false;
    if (df && (!a.date || a.date < df || a.date > dt)) return false;
    return true;
  });
  list = sortAnnList(list, sortBy);

  const total = list.length;
  const page = list.slice(ALL_OFFSET, ALL_OFFSET + PAGE_SIZE);
  document.getElementById("allMeta").innerHTML =
    `整組公告名單：共 <strong style="color:var(--primary)">${total.toLocaleString()}</strong> 筆（全部已爬名單 ${ALL_ANNS.length.toLocaleString()} 筆）`;
  document.getElementById("allPage").textContent = total
    ? `第 ${ALL_OFFSET + 1} – ${Math.min(ALL_OFFSET + PAGE_SIZE, total)} 筆 / 共 ${total} 筆`
    : "0 筆";
  document.getElementById("allPrev").disabled = ALL_OFFSET <= 0;
  document.getElementById("allNext").disabled = ALL_OFFSET + PAGE_SIZE >= total;
  document.getElementById("allTbody").innerHTML = page.map((a, idx) => `
    <tr class="ann-row">
      <td class="col-idx" style="color:var(--muted)">${ALL_OFFSET + idx + 1}</td>
      <td class="col-loc"><div class="loc-city" style="font-weight:700">${esc(a.city || "-")}</div><div class="loc-meta" style="font-size:12px;color:var(--muted)">${esc(a.levels.join("/") || "未標")}${a.ownership ? " (" + esc(a.ownership) + ")" : ""}</div></td>
      <td class="col-school"><div class="school-name" style="font-weight:700">${esc(a.school)}</div>${renderDateBadge(a)}</td>
      <td class="col-tags"><div class="tag-grp">${a.types.map(t => `<span class="tag tag-type">${esc(t)}</span>`).join("") || '<span class="tag-empty">-</span>'}</div><div class="tag-grp">${a.sems.slice(0,2).map(s => `<span class="tag">${esc(s)}</span>`).join("") || '<span class="tag-empty">-</span>'}${renderFilledBadge(a)}${a.is_result ? '<span class="tag tag-res">放榜/錄取</span>' : ''}${a.pdf_text ? '<span class="tag tag-pdf">📑 含PDF</span>' : ''}</div><div class="tag-grp">${renderTrustBadges(a)}</div></td>
      <td class="col-main">
        <div class="ann-title">${esc(a.title)}</div>
        ${renderFilledProofHtml(a)}
        ${renderLinksHtml(a)}
      </td>
    </tr>`).join("");
}

function pageAll(delta) {
  renderAllPool(ALL_OFFSET + delta * PAGE_SIZE);
  window.scrollTo({top: 0, behavior: "smooth"});
}

function switchTab(name) {
  ["all","search","schools","portals"].forEach(t => {
    document.getElementById("tab-" + t).classList.toggle("hidden", t !== name);
    document.getElementById("tb-" + t).classList.toggle("active", t === name);
  });
  if (name === "schools" && !window._dirReady) {
    window._dirReady = true;
    runSchoolDir(0);
  }
}

let SEARCH_TIMER = null;
let RES_LOADED_END = 0;
let PDF_OFFLINE_ACTIVE = false;

function getResBatch() {
  const el = document.getElementById("resBatchSize");
  return el ? parseInt(el.value || "30", 10) : 30;
}

function scheduleSearch() {
  clearTimeout(SEARCH_TIMER);
  document.getElementById("resMeta").innerHTML = '<span style="color:var(--primary)">⏳ 篩選緩衝中...</span>';
  SEARCH_TIMER = setTimeout(() => runSearch(0), 240);
}

function setPdfOffline(val) {
  document.getElementById("pdfOfflineInput").value = val;
}

function extractOfflinePdfExcerpt(pdfText, terms) {
  if (!pdfText) return "";
  const low = pdfText.toLowerCase();
  for (const t of terms) {
    if (!t) continue;
    const pos = low.indexOf(t.toLowerCase());
    if (pos !== -1) {
      const s = Math.max(0, pos - 40);
      const e = Math.min(pdfText.length, pos + t.length + 75);
      return "【PDF內文命中】" + (s > 0 ? "…" : "") + pdfText.slice(s, e).trim() + (e < pdfText.length ? "…" : "");
    }
  }
  return "【PDF內文】" + pdfText.slice(0, 130) + (pdfText.length > 130 ? "…" : "");
}

function renderSearchRow(a, rowIdx) {
  const cleanSnip = (a.snippet || "").trim();
  const exc = a.pdfExcerpt
    ? `<div class="excerpt">${esc(a.pdfExcerpt)}</div>`
    : (cleanSnip && cleanSnip !== "詳如附件" ? `<div class="ann-snippet">${esc(cleanSnip.slice(0, 140))}</div>` : "");
  return `
    <tr class="ann-row">
      <td class="col-idx" style="color:var(--muted)">${rowIdx}</td>
      <td class="col-loc">
        <div class="loc-city" style="font-weight:700">${esc(a.city || "-")}</div>
        <div class="loc-meta" style="font-size:12px;color:var(--muted)">${esc(a.levels.join("/") || "未標")}${a.ownership ? " (" + esc(a.ownership) + ")" : ""}</div>
      </td>
      <td class="col-school">
        <div class="school-name" style="font-weight:700">${esc(a.school)}</div>
        ${renderDateBadge(a)}
      </td>
      <td class="col-tags">
        <div class="tag-grp">${a.types.map(t => `<span class="tag tag-type">${esc(t)}</span>`).join("") || '<span class="tag-empty">-</span>'}</div>
        <div class="tag-grp">
          ${a.sems.slice(0,2).map(s => `<span class="tag ${a.semMode === 'exact' ? 'tag-exact' : ''}">${esc(s)}${a.semMode === 'exact' ? ' ★' : ''}</span>`).join("") || '<span class="tag-empty">-</span>'}
          ${renderFilledBadge(a)}
          ${a.is_result ? '<span class="tag tag-res">放榜/錄取</span>' : ''}
          ${a.is_kinder ? '<span class="tag">幼兒園</span>' : ''}
          ${a.pdf_text ? '<span class="tag tag-pdf">📑 含PDF</span>' : ''}
        </div>
        <div class="tag-grp">${renderTrustBadges(a)}</div>
      </td>
      <td class="col-main">
        <div class="ann-title">${esc(a.title)}</div>
        ${renderFilledProofHtml(a)}
        ${a.matchedSubjs.length ? `<div style="font-size:12px;color:var(--ok);margin-top:3px;font-weight:700;">命中科別：${esc(a.matchedSubjs.join("、"))}</div>` : ""}
        ${exc}
        ${renderLinksHtml(a)}
      </td>
      <td class="col-score" style="font-weight:800" title="${esc(a.scoreDetail || ("條件匹配總分 " + a.score + " 分"))}"><span class="score-lbl">匹配分 </span>${a.score}</td>
    </tr>`;
}

function renderSearchSlice(offset, append = false) {
  const batch = getResBatch();
  const reqOffset = Math.max(0, offset);
  if (!append) RES_OFFSET = reqOffset;
  const page = FILTERED_ANNS.slice(reqOffset, reqOffset + batch);
  RES_LOADED_END = reqOffset + page.length;

  document.getElementById("resPage").textContent = FILTERED_ANNS.length
    ? `已顯示第 ${RES_OFFSET + 1} – ${RES_LOADED_END} 筆 / 共 ${FILTERED_ANNS.length.toLocaleString()} 筆`
    : "0 筆";
  document.getElementById("resPrev").disabled = RES_OFFSET <= 0;
  document.getElementById("resNext").disabled = RES_LOADED_END >= FILTERED_ANNS.length;

  const tbody = document.getElementById("resTbody");
  const html = page.map((a, idx) => renderSearchRow(a, reqOffset + idx + 1)).join("");
  if (!append) {
    tbody.innerHTML = page.length
      ? html
      : '<tr><td colspan="6" style="text-align:center;color:var(--muted);padding:32px;">查無符合條件之招考公告；若科別寫在簡章 PDF 內，請按上方「📑 手動啟動 PDF 內文檢索」。</td></tr>';
  } else if (html) {
    tbody.insertAdjacentHTML("beforeend", html);
  }

  const moreWrap = document.getElementById("resMoreWrap");
  const rem = FILTERED_ANNS.length - RES_LOADED_END;
  if (rem > 0) {
    moreWrap.classList.remove("hidden");
    document.getElementById("resMoreBtn").textContent = `⬇️ 繼續載入下一批 ${Math.min(batch, rem)} 筆（緩衝區還有 ${rem.toLocaleString()} 筆）`;
  } else {
    moreWrap.classList.add("hidden");
  }
}

function executeFilterCore(offset, usePdf) {
  const t0 = performance.now();
  const semSpec = parseSemSpec(document.getElementById("semInput").value);
  const strict = document.getElementById("strictSem").checked;
  const baseSubjs = document.getElementById("subjInput").value.trim().split(/[\s,，、]+/).filter(Boolean);
  const city = document.getElementById("citySel").value;
  const own = document.getElementById("ownSel").value;
  const baseKw = document.getElementById("kwInput").value.trim().toLowerCase();
  const minConf = (document.getElementById("minConfSel") || {}).value || "";
  const freshTier = (document.getElementById("freshTierSel") || {}).value || "current";
  const incRes = document.getElementById("incRes").checked;
  const excKinder = document.getElementById("excKinder").checked;
  const excFilled = !!(document.getElementById("excFilled") && document.getElementById("excFilled").checked);
  const dateFrom = (document.getElementById("dateFrom") || {}).value || "";
  const dateTo = (document.getElementById("dateTo") || {}).value || "";
  const onlyWithDate = (document.getElementById("onlyWithDate") || {}).checked || false;
  const sortBy = (document.getElementById("resSortBy") || {}).value || "default";

  const pdfTokens = usePdf
    ? (document.getElementById("pdfOfflineInput").value || "").trim().split(/[\s,，、]+/).filter(Boolean)
    : [];
  const subjs = [...new Set([...baseSubjs, ...pdfTokens.filter(t => t in SUBJECT_SYNONYMS)])];
  const extraKws = pdfTokens.filter(t => !(t in SUBJECT_SYNONYMS)).map(t => t.toLowerCase());

  const matched = [];
  for (const a of ALL_ANNS) {
    if (a.is_result && !incRes) continue;
    if (a.is_kinder && excKinder) continue;
    if (excFilled && a.filled_status === "filled") continue;
    if (freshTier === "current" && a.freshness === "archive") continue;
    if (freshTier === "active" && a.freshness !== "active") continue;
    if (freshTier === "archive" && a.freshness !== "archive") continue;
    if (minConf === "A" && a.conf_grade !== "A") continue;
    if (minConf === "B" && a.conf_grade !== "A" && a.conf_grade !== "B") continue;
    if (onlyWithDate || dateFrom || dateTo) {
      if (!a.date) continue;
      if (dateFrom && a.date < dateFrom) continue;
      if (dateTo && a.date > dateTo) continue;
    }
    if (selLevels.size && a.levels.length && !a.levels.some(l => selLevels.has(l))) continue;
    if (selLevels.size && !a.levels.length) continue;
    if (city && a.city !== city) continue;
    if (own !== "全部" && a.ownership && a.ownership !== own) continue;

    let typeScore = 15;
    if (selTypes.size) {
      const mt = a.types.filter(t => selTypes.has(t));
      if (!mt.length) continue;
      typeScore = 30 + Math.min(mt.length, 2) * 5;
    }

    const sm = matchSemester(a.sems, semSpec, strict, a.date, a.title);
    if (!sm.ok) continue;

    const attNames = (a.atts || []).map(x => x[0]).join(" ");
    const rawHay = a.school + " " + a.title + " " + (a.snippet || "") + " " + attNames + (usePdf ? " " + (a.pdf_text || "") : "");
    const hay = rawHay.toLowerCase();
    const subjHay = prepareTextForSubjectMatch(rawHay).toLowerCase();
    let matchedSubjs = [];
    let matchedTerms = [];
    let subjScore = 10;
    if (subjs.length) {
      for (const s of subjs) {
        const terms = expandSubject(s);
        const hit = terms.find(t => subjHay.includes(t.toLowerCase()));
        if (hit) {
          matchedSubjs.push(s);
          matchedTerms.push(hit);
        }
      }
      if (!matchedSubjs.length) continue;
      subjScore = 30 + Math.min(matchedSubjs.length, 3) * 5;
    }

    if (baseKw && !hay.includes(baseKw)) continue;
    if (extraKws.length && !extraKws.every(k => hay.includes(k))) continue;
    if (baseKw) matchedTerms.push(baseKw);
    matchedTerms.push(...extraKws);

    let pdfExcerpt = "";
    if (usePdf && a.pdf_text && matchedTerms.length) {
      const pl = prepareTextForSubjectMatch(a.pdf_text).toLowerCase();
      if (matchedTerms.some(t => pl.includes(t.toLowerCase()))) {
        pdfExcerpt = extractOfflinePdfExcerpt(a.pdf_text, matchedTerms);
      }
    }
    const kwBonus = (baseKw || extraKws.length) ? 15 : 0;
    const pdfBonus = pdfExcerpt ? 8 : 0;
    const resPenalty = a.is_result ? 15 : 0;
    const score = Math.max(0, typeScore + sm.score + subjScore + kwBonus + pdfBonus - resPenalty);
    const scoreParts = [`類別 ${typeScore}`, `學期 ${sm.score}`, `科別 ${subjScore}`];
    if (kwBonus) scoreParts.push(`關鍵字 +${kwBonus}`);
    if (pdfBonus) scoreParts.push(`PDF +${pdfBonus}`);
    if (resPenalty) scoreParts.push(`放榜 -${resPenalty}`);
    const scoreDetail = `條件匹配總分 ${score} 分（${scoreParts.join("・")}）`;
    matched.push({...a, semMode: sm.mode, matchedSubjs, pdfExcerpt, score, scoreDetail});
  }

  FILTERED_ANNS = sortAnnList(matched, sortBy);
  const ms = (performance.now() - t0).toFixed(1);
  document.getElementById("resMeta").innerHTML = usePdf
    ? `📑 <strong style="color:#9333ea;">PDF 內文檢索已啟用</strong>：找到 <strong style="color:#9333ea;">${FILTERED_ANNS.length.toLocaleString()}</strong> 筆符合公告（含簡章 PDF 比對｜${ms} ms）`
    : `一般條件篩選：找到 <strong style="color:var(--primary)">${FILTERED_ANNS.length.toLocaleString()}</strong> 筆符合公告（${ms} ms｜未含 PDF 內文）`;
  renderSearchSlice(offset || 0, false);
}

function runSearch(offset) {
  if (PDF_OFFLINE_ACTIVE) {
    PDF_OFFLINE_ACTIVE = false;
    document.getElementById("pdfOfflineCard").classList.remove("active-pdf");
    document.getElementById("btnClearPdfOffline").classList.add("hidden");
    document.getElementById("pdfOfflineBadge").textContent = "未啟用（待手動啟動）";
  }
  executeFilterCore(offset, false);
}

function runPdfOfflineSearch() {
  PDF_OFFLINE_ACTIVE = true;
  document.getElementById("pdfOfflineCard").classList.add("active-pdf");
  document.getElementById("btnClearPdfOffline").classList.remove("hidden");
  executeFilterCore(0, true);
  document.getElementById("pdfOfflineBadge").textContent = `✅ PDF 檢索已啟用（命中 ${FILTERED_ANNS.length} 筆）`;
}

function clearPdfOfflineSearch() {
  document.getElementById("pdfOfflineInput").value = "";
  runSearch(0);
}

function pageSearch(delta) {
  const batch = getResBatch();
  renderSearchSlice(Math.max(0, RES_OFFSET + delta * batch), false);
  window.scrollTo({top: 0, behavior: "smooth"});
}

function loadMoreSearch() {
  renderSearchSlice(RES_LOADED_END, true);
}

function runSchoolDir(offset) {
  DIR_OFFSET = Math.max(0, offset);
  const city = document.getElementById("sCity").value;
  const lvl = document.getElementById("sLvl").value;
  const own = document.getElementById("sOwn").value;
  const kw = document.getElementById("sKw").value.trim().toLowerCase();

  FILTERED_SCHOOLS = ALL_SCHOOLS.filter(s => {
    if (city && s[4] !== city) return false;
    if (lvl && !s[3].split("/").includes(lvl)) return false;
    if (own !== "全部" && s[2] !== own) return false;
    if (kw && !s[1].toLowerCase().includes(kw) && !s[0].toLowerCase().includes(kw)) return false;
    return true;
  });

  const total = FILTERED_SCHOOLS.length;
  const page = FILTERED_SCHOOLS.slice(DIR_OFFSET, DIR_OFFSET + 80);
  document.getElementById("dirMeta").innerHTML = `符合條件共 <strong>${total.toLocaleString()}</strong> 所學校（全台共 ${ALL_SCHOOLS.length.toLocaleString()} 校）`;
  document.getElementById("dirPage").textContent = total
    ? `第 ${DIR_OFFSET + 1} – ${Math.min(DIR_OFFSET + 80, total)} 筆 / 共 ${total} 筆`
    : "0 筆";
  document.getElementById("dirPrev").disabled = DIR_OFFSET <= 0;
  document.getElementById("dirNext").disabled = DIR_OFFSET + 80 >= total;

  document.getElementById("dirTbody").innerHTML = page.map(s => `
    <tr>
      <td style="font-family:monospace">${esc(s[0])}</td>
      <td>${esc(s[4])}</td>
      <td>${esc(s[3])}</td>
      <td>${esc(s[2])}</td>
      <td><strong>${esc(s[1])}</strong></td>
      <td><a href="${esc(s[5])}" target="_blank" rel="noopener">${esc(s[5])}</a></td>
    </tr>`).join("");
}

function pageDir(delta) {
  runSchoolDir(DIR_OFFSET + delta * 80);
}

function exportFilteredCSV() {
  const rows = [["縣市","級別","公私立","學校名稱","學校官網","教職類別","學期","命中科別","公告日期","公告標題","公告網址","來源","評分"]];
  for (const a of FILTERED_ANNS) {
    rows.push([a.city, a.levels.join("/"), a.ownership, a.school, a.school_url, a.types.join("/"), a.sems.join(","), (a.matchedSubjs||[]).join(","), a.date, a.title, a.url, a.src, a.score]);
  }
  const csv = "\ufeff" + rows.map(r => r.map(v => '"' + String(v ?? "").replace(/"/g, '""') + '"').join(",")).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([csv], {type: "text/csv;charset=utf-8;"}));
  a.download = "tw_teacher_search_results.csv";
  a.click();
}

function downloadListTxt() {
  const lines = [
    "# 全台灣公私立高中、高職、國中、國小（含特教學校）官方網站總清單",
    "# 資料來源：中華民國教育部統計處 115 學年度各級學校名錄",
    "# 欄位：學校代碼\t學校名稱\t公私立\t級別\t縣市\t官方網站網址",
    ...ALL_SCHOOLS.map(s => `${s[0]}\t${s[1]}\t${s[2]}\t${s[3]}\t${s[4]}\t${s[5]}`)
  ];
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([lines.join("\n")], {type: "text/plain;charset=utf-8;"}));
  a.download = "list.txt";
  a.click();
}

// v5.23 前端即時雜訊淨化與放榜交叉核對已招滿引擎
const CLIENT_HARD_EXCLUDE_RE = /(?:商借教師|徵聘商借|專案商借|商借人員|借調教師|教師借調|商借公立[^。]{0,12}教師|教學支援(?:工作)?人員[^。]{0,18}(?:認證|培訓|研習)|本土語(?:言)?(?:教學支援)?(?:工作)?人員[^。]{0,18}(?:認證|培訓)|(?:認證計畫|認證簡章|資格認證)(?:簡章)?|徵才管道宣導|教學檔案[^。]{0,12}甄選|性別平等教育議題融入教學教案|教案(?:設計|徵選|甄選|徵件|比賽|競賽|評選|徵集)|藝術才能班[^。]{0,30}(?:招生|鑑定|術科測驗))/;
const CLIENT_RESULT_EXTRA_RE = /(?:錄取名冊|錄取清冊|應考順序|應試順序|順序表|試場平面圖|考場平面圖|試場位置(?:圖)?|考場位置(?:圖)?|複試注意事項|複選注意事項|應試事項|應考事項|甄試事項|成績查詢|成績公告|各科成績結果|成績結果|成績清冊|甄試人員成績|甄選人員成績|參加(?:甄選|甄試)人員名單|甄試名單公告|甄選名單公告|口試名單|試教名單|(?:初試|複試|正備取)?備取遞補名單|遞補名單|分發結果名單|分發作業名單|審查(?:作業)?通過名單|是否(?:辦理)?初[試選]科目|試教範圍|筆試範圍|命題範圍|報名名冊|參加(?:甄選|甄試)?名冊|(?:應考(?:人員)?|應試(?:人員)?|考生|甄選|甄試|招考|初試|複試|初選|複選|口試|試教|面試|筆試|報到|分發|考場|試場)\s*[】\]）)]*\s*(?:注意事項|須知|位置圖|分布|事項))/;
const CLIENT_ACTIVE_CONT_RE = /(?:暨(?:續辦|續招|辦理|公告第|第\s*[一二三四五六七八九十\d]+\s*[次階])|續辦第|續招|開放第.*報名|受理第.*報名|缺額公告|賡續辦理|下次招聘|繼續辦理.*(?:招考|甄選)|及第\s*[一二三四五六七八九十\d]+\s*次(?:招考|甄選)?(?:簡章|公告))/;
const JS_ADMISSION_RESULT_RE = /(?:錄取名單|錄取名冊|錄取清冊|錄取公告|錄取人員|錄取結果|正備取名單|報到名單|正取(?:及|與)?備取(?:人員)?名單|甄選結果|甄試結果|招考結果|結果公告|放榜|榜單|足額錄取|停止後續(?:招考|甄選))/;
const JS_FULL_CLOSE_RE = /(?:足額錄取|停止後續(?:招考|甄選)|已全數錄取|已招滿|全額錄取)/;
const JS_UNFILLED_SIGNAL_RE = /(?:無人(?:員)?報[名考]|無人(?:員)?應試|無人(?:員)?錄取|均從缺|全部從缺|皆從缺|從缺|未達錄取標準|無人達錄取標準|尚有缺額|續辦第|續招|進行第\s*[一二三四五六七八九十\d]+\s*[招次階]|開放第\s*[一二三四五六七八九十\d]+\s*[招次階]|繼續辦理)/;
const JS_ADMIT_CONFIRM_RE = /(?:足額錄取|停止後續(?:招考|甄選)|正取\s*(?!從缺|無人|無\b)[：:1-9一二三四五六七八九\u4e00-\u9fff]|正取\s*\d+\s*名|錄取\s*[1-9一二三四五六七八九]\s*名|錄取名單如下)/;
const JS_ROUND_NO_RE = /第\s*([一二三四五六七八九十\d]{1,3})\s*次(?!公告)/;
const JS_CN_NUM = {"一":1,"二":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9};
const JS_BROAD_SUBJS = new Set(["自然","社會","普通","藝術","藝能科","綜合活動","健體","科技","本土語","國語","英語","視覺藝術","美術","表演藝術","資訊科技","資訊科","動力機械","設計","餐飲","海事","農藝"]);
const JS_CONCRETE_SUBJ_KEYS = Object.keys(SUBJECT_SYNONYMS).filter(k => !JS_BROAD_SUBJS.has(k) && !k.endsWith("群"));
const JS_CONCRETE_SUBJ_SYNS = JS_CONCRETE_SUBJ_KEYS.map(k => [k, (SUBJECT_SYNONYMS[k] || [k]).map(t => t.toLowerCase())]);

function parseCnOrDigitJS(raw) {
  const s = String(raw || "").trim();
  if (!s) return null;
  if (/^\d+$/.test(s)) return parseInt(s, 10);
  if (s === "十") return 10;
  const idx = s.indexOf("十");
  if (idx !== -1) {
    const tens = idx > 0 ? (JS_CN_NUM[s.slice(0, idx)] || 1) : 1;
    const ones = idx < s.length - 1 ? (JS_CN_NUM[s.slice(idx + 1)] || 0) : 0;
    return tens * 10 + ones;
  }
  return JS_CN_NUM[s] || null;
}

function extractRoundNoJS(title) {
  const m = String(title || "").match(JS_ROUND_NO_RE);
  return m ? parseCnOrDigitJS(m[1]) : null;
}

function normSchoolMatchKeyJS(city, school) {
  const c = String(city || "").replace(/台/g, "臺").trim();
  let s = String(school || "").replace(/台/g, "臺").replace(/\s+/g, "").trim();
  if (!s || s === "(詳公告)" || s === "未知學校") return "";
  s = s.replace(/國民中小學/g, "國中小").replace(/國民中學/g, "國中").replace(/國民小學/g, "國小")
       .replace(/高級中等學校/g, "高中").replace(/高級中學/g, "高中")
       .replace(/^(?:[\u4e00-\u9fff]{2,3}[縣市])?(?:[\u4e00-\u9fff]{1,4}[區鄉鎮市])?(?:國立|市立|縣立|私立|財團法人|立)+/, "");
  return s ? `${c}|${s.toLowerCase()}` : "";
}

function extractConcreteSubjectsJS(text) {
  if (!text) return [];
  const prep = prepareTextForSubjectMatch(text).toLowerCase();
  const out = [];
  for (const [k, syns] of JS_CONCRETE_SUBJ_SYNS) {
    for (let i = 0; i < syns.length; i++) {
      if (prep.includes(syns[i])) { out.push(k); break; }
    }
  }
  return out;
}

function semYearSetsJS(sems, title, pubDate) {
  const exact = new Set();
  const years = new Set();
  for (const s of (sems || [])) {
    const st = String(s || "");
    if (/^\d{2,3}-[12]$/.test(st)) {
      exact.add(st);
      years.add(parseInt(st.split("-")[0], 10));
    } else {
      const m = st.match(/^(\d{2,3})/);
      if (m) years.add(parseInt(m[1], 10));
    }
  }
  const tMatches = String(title || "").matchAll(/(1[01]\d)\s*學?年/g);
  for (const m of tMatches) years.add(parseInt(m[1], 10));
  if (!years.size && /^\d{4}-\d{2}-\d{2}$/.test(pubDate || "")) {
    const y = parseInt(pubDate.slice(0, 4), 10) - 1911;
    const mo = parseInt(pubDate.slice(5, 7), 10);
    years.add(mo >= 4 ? y : y - 1);
  }
  return {exact, years};
}

function parseIsoDayMsJS(d) {
  if (!d || !/^\d{4}-\d{2}-\d{2}$/.test(d)) return null;
  const ms = Date.parse(d + "T00:00:00Z");
  return Number.isNaN(ms) ? null : ms;
}

function setsIntersectJS(a, b) {
  for (const x of a) if (b.has(x)) return true;
  return false;
}

function semCompatJS(ve, vy, re, ry) {
  if (ve.size && re.size) return setsIntersectJS(ve, re);
  if (vy.size && ry.size) return setsIntersectJS(vy, ry);
  return false;
}

function typesCompatJS(vt, rt) {
  if (vt && vt.length && rt && rt.length) return vt.some(t => rt.includes(t));
  return true;
}

function reconcileFilledVacanciesJS(anns) {
  const confirmedBySchool = new Map();
  const unfilledBySchool = new Map();

  for (const a of anns) {
    const skey = normSchoolMatchKeyJS(a.city, a.school);
    if (!skey) continue;
    const title = a.title || "";
    const body = a.snippet || "";
    const dtMs = parseIsoDayMsJS(a.date);
    const sy = semYearSetsJS(a.sems, title, a.date);
    const rno = extractRoundNoJS(title);

    if (JS_UNFILLED_SIGNAL_RE.test(title)) {
      if (!unfilledBySchool.has(skey)) unfilledBySchool.set(skey, []);
      unfilledBySchool.get(skey).push({
        dtMs, exact: sy.exact, years: sy.years, types: a.types || [], round: rno,
        subjects: new Set(extractConcreteSubjectsJS(title)),
      });
    }

    if (!a.is_result || !JS_ADMISSION_RESULT_RE.test(title)) continue;
    const isFullClose = JS_FULL_CLOSE_RE.test(title) || JS_FULL_CLOSE_RE.test(body);
    const titleUnf = JS_UNFILLED_SIGNAL_RE.test(title);
    const bodyUnf = JS_UNFILLED_SIGNAL_RE.test(body);
    const bodyAdm = JS_ADMIT_CONFIRM_RE.test(title) || JS_ADMIT_CONFIRM_RE.test(body);

    const admSubjs = new Set();
    const unfSubjs = new Set();
    for (const rawClause of (title + "\n" + body).split(/[\n。；;]+/)) {
      const c = rawClause.trim();
      if (!c) continue;
      const cs = extractConcreteSubjectsJS(c);
      if (!cs.length) continue;
      const cUnf = JS_UNFILLED_SIGNAL_RE.test(c);
      const cAdm = JS_ADMIT_CONFIRM_RE.test(c) || (JS_ADMISSION_RESULT_RE.test(c) && !cUnf);
      if (cUnf && !cAdm) cs.forEach(s => unfSubjs.add(s));
      else if (cAdm && !cUnf) cs.forEach(s => admSubjs.add(s));
    }
    if (!admSubjs.size && !titleUnf && !bodyUnf) {
      extractConcreteSubjectsJS(title).forEach(s => admSubjs.add(s));
    }
    if ((titleUnf || bodyUnf) && !admSubjs.size && !bodyAdm && !isFullClose) continue;
    if (titleUnf && !admSubjs.size && !isFullClose) continue;

    if (!confirmedBySchool.has(skey)) confirmedBySchool.set(skey, []);
    confirmedBySchool.get(skey).push({
      ann: a, title, url: a.url || "", dateStr: a.date || "", dtMs,
      exact: sy.exact, years: sy.years, types: a.types || [], round: rno,
      isKinder: !!a.is_kinder, isTsw: title.includes("教學支援"),
      admSubjs, unfSubjs, isFullClose, bodyAdm,
    });
  }

  const DAY_MS = 86400000;
  for (const v of anns) {
    if (v.is_result || v.filled_status) continue;
    const skey = normSchoolMatchKeyJS(v.city, v.school);
    const cands = confirmedBySchool.get(skey);
    if (!cands || !cands.length) continue;

    const vTitle = v.title || "";
    const vDtMs = parseIsoDayMsJS(v.date);
    const vsy = semYearSetsJS(v.sems, vTitle, v.date);
    const vRound = extractRoundNoJS(vTitle);
    const vIsKinder = !!v.is_kinder;
    const vIsTsw = vTitle.includes("教學支援");
    const vSubjs = new Set(extractConcreteSubjectsJS(vTitle + " " + (v.snippet || "")));
    const unfEvts = unfilledBySchool.get(skey) || [];

    let best = null;
    for (const r of cands) {
      if (r.ann === v || (r.url && v.url && r.url === v.url)) continue;
      if (vIsKinder !== r.isKinder) continue;
      if (vIsTsw !== r.isTsw) continue;
      if (!semCompatJS(vsy.exact, vsy.years, r.exact, r.years)) continue;
      if (!typesCompatJS(v.types, r.types)) continue;
      if (vRound !== null && r.round !== null && vRound !== r.round) continue;

      let dayDiff = null;
      if (vDtMs !== null && r.dtMs !== null) {
        dayDiff = Math.round((r.dtMs - vDtMs) / DAY_MS);
        if (dayDiff < -1 || dayDiff > 120) continue;
      } else if (vRound === null && !(vSubjs.size && r.admSubjs.size)) {
        continue;
      }

      let reopened = false;
      if (r.dtMs !== null) {
        for (const u of unfEvts) {
          if (u.dtMs === null) continue;
          if (r.bodyAdm || r.isFullClose) {
            if (u.dtMs <= r.dtMs) continue;
          } else {
            if (u.dtMs < r.dtMs) continue;
          }
          if (!semCompatJS(vsy.exact, vsy.years, u.exact, u.years)) continue;
          if (!typesCompatJS(v.types, u.types)) continue;
          if (vRound !== null && u.round !== null && vRound !== u.round) continue;
          if (vSubjs.size && u.subjects.size && !setsIntersectJS(vSubjs, u.subjects)) continue;
          reopened = true;
          break;
        }
      }
      if (reopened) continue;

      let status = "", matchedSubjs = [], priority = 0;
      if (vSubjs.size && r.admSubjs.size) {
        const hit = [...vSubjs].filter(s => r.admSubjs.has(s) && !r.unfSubjs.has(s)).sort();
        if (!hit.length) continue;
        matchedSubjs = hit;
        if (hit.length >= vSubjs.size || r.isFullClose) { status = "filled"; priority = 400; }
        else { status = "partial"; priority = 250; }
      } else if (r.admSubjs.size && !vSubjs.size) {
        if ((vRound !== null && vRound === r.round) || r.isFullClose || (dayDiff !== null && dayDiff >= 0 && dayDiff <= 45)) {
          matchedSubjs = [...r.admSubjs].sort().slice(0, 6);
          status = r.isFullClose ? "filled" : "partial";
          priority = status === "filled" ? 300 : 200;
        } else continue;
      } else {
        if (vSubjs.size && setsIntersectJS(vSubjs, r.unfSubjs)) continue;
        const sameRound = vRound !== null && r.round !== null && vRound === r.round;
        const tightWin = vRound === null && r.round === null && dayDiff !== null && dayDiff >= 0 && dayDiff <= 35;
        if (sameRound || r.isFullClose || tightWin) {
          status = "filled";
          matchedSubjs = vSubjs.size <= 3 ? [...vSubjs].sort().slice(0, 4) : [];
          priority = sameRound ? 350 : (r.isFullClose ? 320 : 180);
        } else continue;
      }

      const dOrd = r.dtMs || 0;
      if (!best || priority > best.priority || (priority === best.priority && dOrd > best.dOrd)) {
        best = {priority, dOrd, status, matchedSubjs, r};
      }
    }

    if (best) {
      v.filled_status = best.status;
      v.filled_subjects = best.matchedSubjs;
      v.filled_by_date = best.r.dateStr;
      v.filled_by_title = best.r.title;
      v.filled_by_url = best.r.url;
    }
  }
}

const CLIENT_DIRTY_SNIP_RE = /(?:側邊欄選單\s*主要選單|教育處公告-進階查詢|行政組織架構\s*交通資訊\s*網頁郵件|風樓跫音\s*新風樓剪影|網站導覽\s*最新公告\s*今日午餐|今日午餐\s*網站導覽|主旨標題字串查詢：|總訪客數：|自動登出倒數：|左邊區域內容|右邊區域內容)/;
const CLIENT_SNIP_DATE_RE = /(?:202[3-7]|11[2-6])[-/.]\d{1,2}[-/.]\d{1,2}/g;
const CLIENT_SNIP_LIST_HINT_RE = /(?:重要公告|榮譽榜|最新消息|進階查詢|More\.\.\.|網站導覽|行政組織架構)/;

const CLIENT_POST_NAV_DATE_TAIL_RE = /\s*【202\d-\d{2}-\d{2}】[\s\S]*?(?=\s*【附件】|\s*【簡章PDF內文】|$)/;
const CLIENT_POST_NAV_LABEL_TAIL_RE = /\s*(?:上一[則篇]|下一[則篇]|相關(?:文章|公告|消息))\s*[：:][\s\S]*?(?=\s*【附件】|\s*【簡章PDF內文】|$)/;

function stripPostNavTailJS(snip) {
  if (!snip) return "";
  let s = String(snip);
  if (/(?:公告內容|相關附件|檔案大小|新視窗開啟檔案|校園公告|點閱次數)/.test(s)) {
    s = s.replace(CLIENT_POST_NAV_DATE_TAIL_RE, "");
  }
  s = s.replace(CLIENT_POST_NAV_LABEL_TAIL_RE, "");
  return s.replace(/\s+/g, " ").trim();
}

function isDirtySnippetJS(snip, url, schoolUrl) {
  if (!snip) return false;
  if (CLIENT_DIRTY_SNIP_RE.test(snip)) return true;
  if (snip.includes("跳到主要內容區塊") && snip.includes("網站導覽") && (snip.includes("首頁 >") || snip.includes("行政單位"))) return true;
  const dates = new Set(snip.match(CLIENT_SNIP_DATE_RE) || []);
  if (dates.size >= 4 && CLIENT_SNIP_LIST_HINT_RE.test(snip)) return true;
  if (url && schoolUrl) {
    const nu = String(url).toLowerCase().replace(/^https?:\/\/(www\.)?/, "").replace(/\/+$/, "");
    const ns = String(schoolUrl).toLowerCase().replace(/^https?:\/\/(www\.)?/, "").replace(/\/+$/, "");
    if (nu && ns && nu === ns && (dates.size >= 2 || CLIENT_SNIP_LIST_HINT_RE.test(snip))) return true;
  }
  return false;
}

async function boot() {
  const [schoolsArr, annsArr] = await Promise.all([
    decompressB64Json(SCHOOLS_GZ_B64),
    decompressB64Json(ANNS_GZ_B64)
  ]);
  ALL_SCHOOLS = schoolsArr;
  let hasBackendFilled = false;
  const parsedAnns = [];
  for (const r of annsArr) {
    const rawTitle = String(r[8] || "");
    const compactTitle = rawTitle.replace(/\s+/g, "");
    if (CLIENT_HARD_EXCLUDE_RE.test(rawTitle) || CLIENT_HARD_EXCLUDE_RE.test(compactTitle)) continue;
    const fm = Array.isArray(r[21]) ? r[21] : null;
    if (fm && fm[0]) hasBackendFilled = true;
    let isRes = !!r[11];
    if (!isRes && CLIENT_RESULT_EXTRA_RE.test(compactTitle) && !CLIENT_ACTIVE_CONT_RE.test(compactTitle)) {
      isRes = true;
    }
    const rawSnip = stripPostNavTailJS(r[13] || "");
    const cleanSnip = isDirtySnippetJS(rawSnip, r[9], r[4]) ? "" : rawSnip;
    parsedAnns.push({
      city: r[0],
      levels: r[1] ? r[1].split("/") : [],
      ownership: r[2],
      school: r[3],
      school_url: r[4],
      types: r[5] ? r[5].split("/") : [],
      sems: r[6] ? r[6].split(",") : [],
      date: r[7],
      title: rawTitle,
      url: r[9],
      src: r[10],
      is_result: isRes,
      is_kinder: !!r[12],
      snippet: cleanSnip,
      pdf_text: r[14] || "",
      atts: Array.isArray(r[15]) ? r[15] : [],
      conf_grade: r[16] || "",
      conf_score: r[17] || 0,
      multi_src: r[18] || 1,
      freshness: r[19] || "recent",
      origin_ver: Array.isArray(r[20]) ? (r[20][2] || "") : "",
      upgraded_by: Array.isArray(r[20]) ? (r[20][3] || "") : "",
      filled_status: fm ? (fm[0] || "") : "",
      filled_subjects: fm && Array.isArray(fm[1]) ? fm[1] : [],
      filled_by_date: fm ? (fm[2] || "") : "",
      filled_by_title: fm ? (fm[3] || "") : "",
      filled_by_url: fm ? (fm[4] || "") : ""
    });
  }
  ALL_ANNS = parsedAnns;
  if (!hasBackendFilled) {
    reconcileFilledVacanciesJS(ALL_ANNS);
  }

  const byCity = {};
  for (const s of ALL_SCHOOLS) {
    const c = s[4];
    const st = byCity[c] || (byCity[c] = {total:0,pub:0,priv:0,"高中":0,"高職":0,"國中":0,"國小":0,anns:0});
    st.total++;
    if (s[2] === "公立") st.pub++; else st.priv++;
    for (const l of s[3].split("/")) if (l in st) st[l]++;
  }
  for (const a of ALL_ANNS) {
    if (!a.is_result && byCity[a.city]) byCity[a.city].anns++;
  }

  const cities = Object.keys(byCity).sort((a,b) => byCity[b].total - byCity[a].total);
  const optHtml = cities.map(c => `<option value="${esc(c)}">${esc(c)}（${byCity[c].total}校 / ${byCity[c].anns}則招考）</option>`).join("");
  document.getElementById("citySel").innerHTML = '<option value="">全台灣（不限縣市）</option>' + optHtml;
  document.getElementById("sCity").innerHTML = '<option value="">全台灣 22 縣市</option>' + optHtml;

  document.getElementById("headerSub").textContent =
    `資料基準：教育部 115 學年度名錄（${ALL_SCHOOLS.length.toLocaleString()} 校）｜全台預爬更新：${SUMMARY.crawled_at || ""}｜涵蓋 ${SUMMARY.covered_cities || 22}/22 縣市・20 大官方平台`;
  document.getElementById("dbBadge").textContent =
    `收錄 ${ALL_ANNS.length.toLocaleString()} 筆公告（A級高信度 ${(SUMMARY.grade_a_count || 0).toLocaleString()} 筆）`;

  document.getElementById("kpiGrid").innerHTML = [
    ["全台收錄學校", ALL_SCHOOLS.length.toLocaleString() + " 校"],
    ["已覆蓋縣市／學校", `${SUMMARY.covered_cities || 0}/22 縣市・${(SUMMARY.schools_with_announcements || 0).toLocaleString()} 校`],
    ["已預爬去重公告", ALL_ANNS.length.toLocaleString() + " 筆"],
    ["招考中有效公告", (SUMMARY.active_announcements || 0).toLocaleString() + " 筆"],
    ["高信度 A 級比例", `${SUMMARY.grade_a_pct || 0}%（${(SUMMARY.grade_a_count || 0).toLocaleString()} 筆）`],
    ["公告日／內文完整率", `日期 ${SUMMARY.dated_pct || 0}%｜內文 ${SUMMARY.body_pct || 0}%`],
  ].map(([k,v]) => `<div class="kpi"><div class="k-label">${k}</div><div class="k-val">${v}</div></div>`).join("");

  document.getElementById("cityStatTbody").innerHTML = cities.map(c => {
    const s = byCity[c];
    return `<tr>
      <td><strong>${esc(c)}</strong></td>
      <td style="text-align:right;font-family:monospace">${s.total}</td>
      <td style="text-align:right;font-family:monospace">${s.pub}</td>
      <td style="text-align:right;font-family:monospace">${s.priv}</td>
      <td style="text-align:right;font-family:monospace">${s["高中"]}</td>
      <td style="text-align:right;font-family:monospace">${s["高職"]}</td>
      <td style="text-align:right;font-family:monospace">${s["國中"]}</td>
      <td style="text-align:right;font-family:monospace">${s["國小"]}</td>
      <td style="text-align:right;font-family:monospace;font-weight:700;color:var(--primary)">${s.anns}</td>
    </tr>`;
  }).join("");

  renderChips();
  renderAllPool(0);
  runSearch(0);
}

boot().catch(err => {
  document.getElementById("headerSub").textContent = "載入資料發生錯誤：" + err.message;
});
</script>
</body>
</html>
"""


def gzip_b64(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    comp = gzip.compress(raw, compresslevel=9)
    return base64.b64encode(comp).decode("ascii")


def build() -> None:
    from datetime import datetime as _dt

    from scraper.data_migrator import upgrade_and_reconcile_announcements
    from scraper.models import Announcement
    from scraper.version import APP_VERSION_TAG

    schools_raw = json.loads((DATA_DIR / "schools.json").read_text(encoding="utf-8"))
    anns_loaded = [Announcement.from_dict(x) for x in json.loads((DATA_DIR / "precrawled_announcements.json").read_text(encoding="utf-8"))]
    anns_reconciled, _rep = upgrade_and_reconcile_announcements(
        anns_loaded, source_version_hint=APP_VERSION_TAG, force_reclassify=False
    )
    anns_raw = [a.to_dict() for a in anns_reconciled]
    summary_path = DATA_DIR / "precrawled_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}

    tot_anns = len(anns_raw)
    valid_cities = {s["city"] for s in schools_raw}
    cov_cities = len({a.get("city") for a in anns_raw if a.get("city") in valid_cities})
    cov_schools = len({(a.get("city"), a.get("school_name")) for a in anns_raw if a.get("school_name")})
    active_cnt = sum(1 for a in anns_raw if not a.get("is_result_notice"))
    grade_a_cnt = sum(1 for a in anns_raw if a.get("confidence_grade") == "A")
    dated_cnt = sum(1 for a in anns_raw if a.get("published_date"))
    body_cnt = sum(1 for a in anns_raw if (a.get("body_text") or "").strip())
    summary.update({
        "crawled_at": _dt.now().strftime("%Y-%m-%d %H:%M"),
        "total_announcements": tot_anns,
        "active_announcements": active_cnt,
        "schools_with_announcements": cov_schools,
        "covered_cities": cov_cities,
        "grade_a_count": grade_a_cnt,
        "grade_a_pct": round(grade_a_cnt * 100 / tot_anns, 1) if tot_anns else 0,
        "dated_pct": round(dated_cnt * 100 / tot_anns, 1) if tot_anns else 0,
        "body_pct": round(body_cnt * 100 / tot_anns, 1) if tot_anns else 0,
    })
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    schools_compact = [
        [s["code"], s["name"], s["ownership"], "/".join(s["levels"]), s["city"], s["url"]]
        for s in schools_raw
    ]
    def _pack_html_preview(a: dict) -> str:
        body = (a.get("body_text") or "").split("【簡章PDF內文】", 1)[0].strip()
        snip = (a.get("snippet") or "").split("【簡章PDF內文】", 1)[0].strip()
        return (body[:320] if body else snip[:220]).strip()

    def _pack_pdf_preview(a: dict) -> str:
        pdf = (a.get("pdf_text") or "").strip()
        if not pdf:
            body = a.get("body_text") or ""
            idx_pdf = body.find("【簡章PDF內文】")
            if idx_pdf != -1:
                pdf = body[idx_pdf + len("【簡章PDF內文】") :].strip()
        return pdf[:1200]

    def _pack_atts(a: dict) -> list:
        out = []
        for x in (a.get("attachment_urls") or [])[:5]:
            if isinstance(x, dict) and x.get("url"):
                out.append([str(x.get("name") or "附加檔案")[:70], str(x.get("url"))])
        return out

    def _pack_row(a: dict) -> list:
        row = [
            a.get("city", ""),
            "/".join(a.get("levels") or []),
            a.get("ownership", ""),
            a.get("school_name", "") or "(詳公告)",
            a.get("school_url", ""),
            "/".join(a.get("recruit_types") or []),
            ",".join(a.get("semesters") or []),
            a.get("published_date", ""),
            a.get("title", ""),
            a.get("url", ""),
            a.get("cms_detected", ""),
            1 if a.get("is_result_notice") else 0,
            1 if a.get("is_kindergarten") else 0,
            _pack_html_preview(a),
            _pack_pdf_preview(a),
            _pack_atts(a),
            a.get("confidence_grade", ""),
            int(a.get("confidence_score") or 0),
            len(a.get("verified_sources") or []) or 1,
            a.get("freshness_status", "recent"),
            [
                str(a.get("uid") or ""),
                int(a.get("schema_version") or 1),
                str(a.get("origin_version") or ""),
                str(a.get("upgraded_by_version") or ""),
                str(a.get("first_seen_at") or "")[:10],
            ],
        ]
        f_stat = str(a.get("filled_status") or "").strip()
        if f_stat:
            row.append([
                f_stat,
                list(a.get("filled_subjects") or [])[:6],
                str(a.get("filled_by_date") or ""),
                str(a.get("filled_by_title") or "")[:80],
                str(a.get("filled_by_url") or ""),
            ])
        return row

    anns_compact = [_pack_row(a) for a in anns_raw]

    from scraper.curriculum import CURRICULUM_GROUPS, SUBJECT_SYNONYMS

    html_doc = (
        HTML_TEMPLATE
        .replace("v5.3", APP_VERSION_TAG)
        .replace("__SCHOOLS_GZ__", gzip_b64(schools_compact))
        .replace("__ANNS_GZ__", gzip_b64(anns_compact))
        .replace("__SUMMARY_JSON__", json.dumps(summary, ensure_ascii=False))
        .replace("__CURRICULUM_GROUPS__", json.dumps(CURRICULUM_GROUPS, ensure_ascii=False))
        .replace("__SUBJECT_SYNONYMS__", json.dumps(SUBJECT_SYNONYMS, ensure_ascii=False))
    )

    art_dir = Path("/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/f487f2b8-d75a-4f84-84df-6303017fd6ac")
    targets = [
        Path(f"/home/antigravity/tw_teacher_search_full_{APP_VERSION_TAG}.html"),
        Path("/home/antigravity/tw_teacher_search_full.html"),
    ]
    if art_dir.exists():
        targets.append(art_dir / f"tw_teacher_search_full_{APP_VERSION_TAG}.html")
    for p in targets:
        p.write_text(html_doc, encoding="utf-8")
        print(f"Wrote {p} ({p.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    build()
