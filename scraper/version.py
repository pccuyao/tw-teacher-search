"""集中版本號與資料結構版號管理（Single Source of Truth）：所有介面、API、匯出檔、遷移引擎與壓縮包皆引用此檔。"""

from __future__ import annotations

APP_VERSION = "5.23.0"
APP_VERSION_TAG = "v5.23"
BUILD_DATE = "2026-12-28"

# 跨版本資料自洽版本常數
DATA_SCHEMA_VERSION = 3                  # 結構變更時單調遞增（v5.23 新增放榜核對已招滿標記）
CLASSIFIER_VERSION = "2026.12.v5.23"     # 課綱／分類／學期／分層／雜訊過濾規則更新時遞增，觸發舊版資料無損自動升級
MIN_READER_VERSION = "5.6"               # 雲端精簡陣列 [0..19] 向下相容最低讀取版本
