"""
跨平台永久本機使用者資料夾管理（v5.7）：
將 GitHub 金鑰、Webhook 設定、已爬公告庫、校網指紋與歷史動態永久保存於系統標準使用者目錄，
避免未來升級新版 ZIP 解壓到新資料夾時必須重填金鑰／Webhook 或重爬資料！

各作業系統預設儲存路徑：
  - Windows : %APPDATA%\\TWTeacherSearch
  - macOS   : ~/Library/Application Support/TWTeacherSearch
  - Linux   : $XDG_DATA_HOME/TWTeacherSearch（預設 ~/.local/share/TWTeacherSearch）
  - 自訂覆蓋 : 環境變數 TW_TEACHER_DATA_DIR（供 CI／自動化測試／可攜模式使用）
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Dict, Tuple

APP_FOLDER_NAME = "TWTeacherSearch"


def get_user_data_dir() -> Path:
    """回傳並自動建立跨平台本機永久資料夾路徑。"""
    env_override = os.environ.get("TW_TEACHER_DATA_DIR", "").strip()
    if env_override:
        p = Path(env_override).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    sys_name = platform.system().lower()
    if sys_name == "windows" or os.name == "nt":
        base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else (Path.home() / "AppData" / "Roaming")
        p = root / APP_FOLDER_NAME
    elif sys_name == "darwin":
        p = Path.home() / "Library" / "Application Support" / APP_FOLDER_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        root = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
        p = root / APP_FOLDER_NAME

    p.mkdir(parents=True, exist_ok=True)
    return p


def get_cloud_sync_path(user_data_dir: Path | None = None) -> Path:
    return (user_data_dir or get_user_data_dir()) / "cloud_sync.json"


def get_precrawled_path(user_data_dir: Path | None = None) -> Path:
    return (user_data_dir or get_user_data_dir()) / "precrawled_announcements.json"


def _file_sha256_short(path: Path) -> str:
    if not path.exists():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _chmod_owner_only(path: Path) -> None:
    """在 macOS / Linux 將含金鑰或 Webhook 的設定檔設為僅本人可讀寫 (0600)。"""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass


def migrate_and_merge_seed_data(
    bundled_data_dir: Path,
    user_data_dir: Path | None = None,
) -> Dict[str, object]:
    """
    啟動時自動執行「舊版遷移 ＋ 新版內建種子資料嚴格去重合併」：
    1. 若使用者 AppData 尚未有 `cloud_sync.json` / `scan_state.json` / `change_history.json`，
       自動從程式目錄 `data/` 遷移過去，絕不覆蓋 AppData 既有的金鑰與 Webhook！
    2. 若新版內建了更新的 `data/scan_state.json` 校網指紋，僅「補入缺少或較新」的 `sites` 端點，
       完整保留使用者的 `tracker_config`（含 Webhook、追蹤條件、間隔）。
    3. 若新版內建的 `data/precrawled_announcements.json` 指紋有更新（尚未合併過），
       與 AppData 既有公告庫進行嚴格去重合併（保留較完整內文／日期／多來源驗證），
       確保升級新版不重爬、不丟失台灣本機紀錄、也絕不產生重複！
    """
    udir = user_data_dir or get_user_data_dir()
    udir.mkdir(parents=True, exist_ok=True)

    # 若環境變數或測試將 user_data_dir 指向與 bundled_data_dir 相同路徑，無需遷移
    try:
        if udir.resolve() == bundled_data_dir.resolve():
            return {"same_dir": True, "user_data_dir": str(udir)}
    except Exception:
        pass

    info: Dict[str, object] = {
        "user_data_dir": str(udir),
        "migrated_files": [],
        "seed_merged": False,
        "sites_merged": 0,
    }

    # 1. 首次遷移機密設定檔與歷史檔（僅當 AppData 尚未存在時才複製）
    for fname in ("cloud_sync.json", "change_history.json"):
        src = bundled_data_dir / fname
        dst = udir / fname
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
            if fname == "cloud_sync.json":
                _chmod_owner_only(dst)
            info["migrated_files"].append(fname)  # type: ignore[union-attr]

    # 2. 合併 scan_state.json：絕不覆蓋使用者 tracker_config（Webhook 與追蹤條件），僅補齊校網指紋
    bundled_scan = bundled_data_dir / "scan_state.json"
    user_scan = udir / "scan_state.json"
    if bundled_scan.exists():
        if not user_scan.exists():
            shutil.copy2(bundled_scan, user_scan)
            _chmod_owner_only(user_scan)
            info["migrated_files"].append("scan_state.json")  # type: ignore[union-attr]
        else:
            try:
                u_st = json.loads(user_scan.read_text(encoding="utf-8"))
                b_st = json.loads(bundled_scan.read_text(encoding="utf-8"))
                u_sites = u_st.setdefault("sites", {})
                b_sites = b_st.get("sites") or {}
                added_sites = 0
                for code, b_rec in b_sites.items():
                    if not isinstance(b_rec, dict):
                        continue
                    cur = u_sites.get(code)
                    if not isinstance(cur, dict):
                        u_sites[code] = b_rec
                        added_sites += 1
                    elif str(b_rec.get("last_checked_at") or "") > str(cur.get("last_checked_at") or ""):
                        u_sites[code] = b_rec
                        added_sites += 1
                if added_sites > 0:
                    user_scan.write_text(json.dumps(u_st, ensure_ascii=False, indent=2), encoding="utf-8")
                    info["sites_merged"] = added_sites
            except Exception:
                pass

    # 3. 合併 precrawled_announcements.json（記錄已合併過的 seed hash，避免每次啟動重複重跑）
    bundled_anns = bundled_data_dir / "precrawled_announcements.json"
    user_anns = udir / "precrawled_announcements.json"
    seed_meta_path = udir / ".seed_meta.json"

    if bundled_anns.exists():
        b_hash = _file_sha256_short(bundled_anns)
        prev_meta: Dict[str, str] = {}
        if seed_meta_path.exists():
            try:
                prev_meta = json.loads(seed_meta_path.read_text(encoding="utf-8"))
            except Exception:
                prev_meta = {}

        if not user_anns.exists():
            shutil.copy2(bundled_anns, user_anns)
            seed_meta_path.write_text(json.dumps({"merged_seed_hash": b_hash}, indent=2), encoding="utf-8")
            info["migrated_files"].append("precrawled_announcements.json")  # type: ignore[union-attr]
        elif prev_meta.get("merged_seed_hash") != b_hash:
            try:
                from .dedup import strict_deduplicate_announcements
                from .models import Announcement

                u_list = [Announcement(**x) for x in json.loads(user_anns.read_text(encoding="utf-8")) if isinstance(x, dict)]
                b_list = [Announcement(**x) for x in json.loads(bundled_anns.read_text(encoding="utf-8")) if isinstance(x, dict)]
                merged, _stats = strict_deduplicate_announcements(u_list + b_list)
                user_anns.write_text(json.dumps([a.to_dict() for a in merged], ensure_ascii=False), encoding="utf-8")
                seed_meta_path.write_text(json.dumps({"merged_seed_hash": b_hash}, indent=2), encoding="utf-8")
                info["seed_merged"] = True
            except Exception:
                pass

    return info
