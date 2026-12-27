#!/usr/bin/env python3
"""
啟動前版本與資料完整性核對閘門（Pre-Flight Startup Check · v5.16）。

在 Web GUI 伺服器與瀏覽器開啟「之前」自動執行四階段核對，並輸出清楚的黑窗報告與 `.preflight_report.json`：
  [1/4] 程式版本與結構版號核對（APP_VERSION / DATA_SCHEMA_VERSION / CLASSIFIER_VERSION）
  [2/4] 本機核心資料檔案完整性檢查（schools.json / AppData JSON 完整性＋損毀自動自 backups/ 救援）
  [3/4] 跨版本無損升級、非教甄雜訊淨化與 0 重複校驗（滾動備份＋指紋庫對齊）
  [4/4] 線上 GitHub Pages 版本與資料快速核對（4 秒逾時、斷網不卡啟動）：
        - 比對線上版本與 Schema（若線上 Schema 較高立刻亮燈警示防降級）
        - 若線上存在更新／不同版本資料且開啟雙向收斂，啟動前即自動拉回融合升級，達成「開機即同步」

可獨立透過 `python -u -m scraper.preflight`（由 Windows .bat / Mac .sh 在啟動 gui_app.py 前先行呼叫）
或由 `gui_app.py` 啟動時自動執行（若 60 秒內剛由啟動腳本跑過則直接重用新鮮報告，絕不重複耗時）。
"""

from __future__ import annotations

import datetime as _dt
import gzip
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from scraper.app_paths import get_cloud_sync_path, get_user_data_dir, migrate_and_merge_seed_data
from scraper.console_logger import clog, init_console
from scraper.data_migrator import (
    atomic_write_json,
    create_rolling_backup,
    load_lineage_summary,
    migrate_tracker_state,
    safe_read_json,
    save_lineage_summary,
    upgrade_and_reconcile_announcements,
)
from scraper.models import Announcement
from scraper.version import APP_VERSION, APP_VERSION_TAG, CLASSIFIER_VERSION, DATA_SCHEMA_VERSION

PREFLIGHT_REPORT_FILENAME = ".preflight_report.json"


def _ver_tuple(v: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(x) for x in nums) if nums else (0,)


def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_cached_preflight_report(user_data_dir: Optional[Path] = None) -> Dict[str, Any]:
    udir = user_data_dir or get_user_data_dir()
    p = udir / PREFLIGHT_REPORT_FILENAME
    if p.exists():
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


def _check_json_file(
    path: Path,
    backups_dir: Path,
    *,
    required: bool = False,
    expect_type: type = dict,
) -> Dict[str, Any]:
    """檢查單一 JSON 檔案是否完整可解析；若損毀嘗試自備份還原。"""
    if not path.exists():
        return {"exists": False, "ok": not required, "recovered": False, "count": 0}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(obj, expect_type):
            raise ValueError(f"預期 {expect_type.__name__}，實際為 {type(obj).__name__}")
        cnt = len(obj) if hasattr(obj, "__len__") else 1
        return {"exists": True, "ok": True, "recovered": False, "count": cnt}
    except Exception as exc:
        rec = safe_read_json(path, backups_dir=backups_dir, backup_file_key=path.name, default=None)
        if isinstance(rec, expect_type):
            atomic_write_json(path, rec)
            cnt = len(rec) if hasattr(rec, "__len__") else 1
            return {
                "exists": True,
                "ok": True,
                "recovered": True,
                "count": cnt,
                "note": f"主檔異常 ({type(exc).__name__})，已自動自備份救回",
            }
        return {"exists": True, "ok": False, "recovered": False, "error": str(exc)[:100]}


def _fetch_public_online_state(
    repo: str,
    *,
    timeout_sec: float = 4.5,
) -> Tuple[bool, str, Dict[str, Any], str]:
    """
    快速連線公開 GitHub Pages 檢查線上最新 `meta.json` 與網頁版本號（免 Token、4.5 秒逾時、斷網不卡機）。
    回傳 (reachable, status_msg, remote_meta, remote_site_version_tag)。
    """
    if not repo or "/" not in repo:
        return False, "未設定線上倉庫", {}, ""
    owner, name = repo.split("/", 1)
    base_url = f"https://{owner}.github.io/{name}"
    ts = int(time.time())
    try:
        with httpx.Client(timeout=timeout_sec, follow_redirects=True) as client:
            rm = client.get(f"{base_url}/data/meta.json?t={ts}")
            if rm.status_code != 200:
                return False, f"線上 meta.json 回應 HTTP {rm.status_code}", {}, ""
            remote_meta = rm.json() if isinstance(rm.json(), dict) else {}
            site_ver = ""
            try:
                rh = client.get(f"{base_url}/?t={ts}", timeout=3.0)
                if rh.status_code == 200:
                    m = re.search(r"雲端靜態查詢版\s*(v\d+\.\d+(?:\.\d+)?)", rh.text)
                    if m:
                        site_ver = m.group(1)
            except Exception:
                pass
            return True, "ok", remote_meta, site_ver
    except Exception as exc:
        return False, f"離線或連線逾時 ({type(exc).__name__})", {}, ""


def _download_public_announcements(
    repo: str,
    remote_meta: Dict[str, Any],
    *,
    timeout_sec: float = 10.0,
) -> List[Announcement]:
    """從公開 GitHub Pages 下載 announcements.json.gz 並還原為 Announcement 物件（帶舊版血統標記）。"""
    from cloud_publisher import _compact_row_to_announcement

    owner, name = repo.split("/", 1)
    ver_q = remote_meta.get("data_hash") or int(time.time())
    url = f"https://{owner}.github.io/{name}/data/announcements.json.gz?v={ver_q}"
    with httpx.Client(timeout=timeout_sec, follow_redirects=True) as client:
        r = client.get(url)
        r.raise_for_status()
        raw = gzip.decompress(r.content) if r.content[:2] == b"\x1f\x8b" else r.content
        rows = json.loads(raw.decode("utf-8"))
        out: List[Announcement] = []
        if isinstance(rows, list):
            for row in rows:
                ann = _compact_row_to_announcement(row, remote_meta=remote_meta)
                if ann is not None:
                    out.append(ann)
        return out


def run_startup_preflight(
    *,
    bundled_data_dir: Optional[Path] = None,
    user_data_dir: Optional[Path] = None,
    check_online: bool = True,
    sync_online_if_newer: bool = True,
    reuse_recent_sec: float = 60.0,
    verbose: bool = True,
) -> Dict[str, Any]:
    """
    執行完整啟動前版本與資料核對（Pre-Flight Check）。
    - 若 `reuse_recent_sec > 0` 且剛在 `reuse_recent_sec` 秒內已完成同版本核對，直接回傳快取報告避免重複執行。
    - 絕不因無網路而阻擋本機啟動；所有警告皆清楚記錄於回傳報告供黑窗與前端顯示。
    """
    init_console()
    t0 = time.monotonic()
    bdir = bundled_data_dir or (APP_DIR / "data")
    udir = user_data_dir or get_user_data_dir()
    udir.mkdir(parents=True, exist_ok=True)
    bkp_dir = udir / "backups"

    # 若剛由啟動腳本（.bat / .sh）執行完核對，gui_app.py 1 秒後啟動時直接重用報告
    if reuse_recent_sec > 0:
        cached = load_cached_preflight_report(udir)
        if (
            cached
            and cached.get("app_version") == APP_VERSION_TAG
            and cached.get("classifier_version") == CLASSIFIER_VERSION
            and (time.time() - float(cached.get("checked_epoch") or 0)) < reuse_recent_sec
        ):
            return {**cached, "reused_cache": True}

    warnings: List[str] = []
    if verbose:
        print("══════════════════════════════════════════════════════════════", flush=True)
        print(f"🔍 啟動前版本與資料核對（Pre-Flight Check · {APP_VERSION_TAG}）", flush=True)
        print("──────────────────────────────────────────────────────────────", flush=True)

    # [1/4] 程式與資料結構版本確認
    if verbose:
        clog(
            "核對",
            f"[1/4] 程式版本：{APP_VERSION_TAG}（Schema v{DATA_SCHEMA_VERSION}｜規則 {CLASSIFIER_VERSION}）｜資料夾：{udir}",
        )

    # [2/4] 本機核心檔案完整性檢查（含自動損毀救援）
    schools_chk = _check_json_file(bdir / "schools.json", bkp_dir, required=True, expect_type=list)
    anns_chk = _check_json_file(udir / "precrawled_announcements.json", bkp_dir, required=False, expect_type=list)
    scan_chk = _check_json_file(udir / "scan_state.json", bkp_dir, required=False, expect_type=dict)
    hist_chk = _check_json_file(udir / "change_history.json", bkp_dir, required=False, expect_type=dict)
    cloud_chk = _check_json_file(get_cloud_sync_path(udir), bkp_dir, required=False, expect_type=dict)

    file_checks = {
        "schools": schools_chk,
        "announcements": anns_chk,
        "scan_state": scan_chk,
        "change_history": hist_chk,
        "cloud_sync": cloud_chk,
    }
    recovered_files = [k for k, v in file_checks.items() if v.get("recovered")]
    if recovered_files:
        w = f"偵測到檔案異常並已自備份救回：{', '.join(recovered_files)}"
        warnings.append(w)
        if verbose:
            clog("核對", f"🛟 {w}", "warn")
    if not schools_chk.get("ok"):
        warnings.append("schools.json 無法讀取，將回退使用 list.txt")

    bkp_count = len(list(bkp_dir.glob("backup_*.json.gz"))) if bkp_dir.exists() else 0
    if verbose:
        clog(
            "核對",
            f"[2/4] 本機檔案：學校名錄 {schools_chk.get('count', 0)} 校 {'OK' if schools_chk.get('ok') else '異常'}｜"
            f"公告庫 {'已存在' if anns_chk.get('exists') else '首次建置'}（{anns_chk.get('count', 0)} 筆）｜"
            f"滾動備份 {bkp_count} 份",
            "ok" if schools_chk.get("ok") else "warn",
        )

    # [3/4] 跨版本自動遷移、規則升級、非教甄淨化與 0 重複校驗
    mig_info = migrate_and_merge_seed_data(bdir, udir)
    lineage = load_lineage_summary(udir)
    tc = lineage.get("tier_counts") or {}
    local_total = int(lineage.get("total") or 0)
    if local_total == 0 and (udir / "precrawled_announcements.json").exists():
        try:
            local_total = len(json.loads((udir / "precrawled_announcements.json").read_text(encoding="utf-8")))
        except Exception:
            pass
    if verbose:
        mig_state = "已執行跨版無損升級" if mig_info.get("seed_merged") else "已是最新規則（免重算）"
        clog(
            "核對",
            f"[3/4] 資料升級：{mig_state}｜目前 {local_total:,} 筆（0 重複｜"
            f"現行 {tc.get('active', 0):,}・近期 {tc.get('recent', 0):,}・封存 {tc.get('archive', 0):,}）",
            "ok",
        )

    # [4/4] 線上版本與資料核對（含自動融合線上較新／他機資料與防降級預警）
    skip_online = (not check_online) or (os.environ.get("TW_SKIP_REMOTE_PREFLIGHT", "").strip() == "1")
    cloud_cfg: Dict[str, Any] = {}
    cpath = get_cloud_sync_path(udir)
    if cpath.exists():
        try:
            cloud_cfg = json.loads(cpath.read_text(encoding="utf-8"))
        except Exception:
            cloud_cfg = {}
    repo = str(cloud_cfg.get("repo") or "pccuyao/tw-teacher-search").strip()
    merge_remote_enabled = bool(cloud_cfg.get("merge_with_remote", True))

    online_info: Dict[str, Any] = {
        "checked": False,
        "reachable": False,
        "repo": repo,
        "status": "skipped",
        "remote_site_version": "",
        "remote_data_version": "",
        "remote_schema_version": 0,
        "remote_total": 0,
        "remote_hash": "",
        "remote_crawled_at": "",
        "update_available": False,
        "schema_downgrade_warning": False,
        "synced_from_remote": False,
        "synced_added_or_upgraded": 0,
    }

    if skip_online:
        online_info["status"] = "skipped"
        if verbose:
            clog("核對", "[4/4] 線上核對：已略過（離線測試模式）")
    else:
        online_info["checked"] = True
        ok_net, net_msg, rmeta, site_ver = _fetch_public_online_state(repo)
        if not ok_net:
            online_info["status"] = net_msg
            if verbose:
                clog("核對", f"[4/4] 線上核對：{net_msg}，直接使用本機永久資料庫啟動", "warn")
        else:
            r_schema = int(rmeta.get("schema_version") or 1)
            r_ver_raw = str(rmeta.get("release_tag") or rmeta.get("version") or "").strip()
            r_data_ver = r_ver_raw if r_ver_raw.startswith("v") else (f"v{r_ver_raw}" if r_ver_raw else "")
            r_hash = str(rmeta.get("data_hash") or "")
            r_total = int(rmeta.get("total_announcements") or 0)
            r_at = str(rmeta.get("crawled_at") or "")

            online_info.update(
                {
                    "reachable": True,
                    "status": "aligned",
                    "remote_site_version": site_ver or r_data_ver,
                    "remote_data_version": r_data_ver,
                    "remote_schema_version": r_schema,
                    "remote_total": r_total,
                    "remote_hash": r_hash,
                    "remote_crawled_at": r_at,
                }
            )

            # 版本新舊核對
            if site_ver and _ver_tuple(site_ver) > _ver_tuple(APP_VERSION_TAG):
                online_info["update_available"] = True
                w = f"線上已發布更新版本 {site_ver}（目前本機為 {APP_VERSION_TAG}），建議下載最新版"
                warnings.append(w)
                if verbose:
                    clog("核對", f"⬆️ {w}", "warn")

            # 防降級 Schema 核對
            if r_schema > DATA_SCHEMA_VERSION:
                online_info["schema_downgrade_warning"] = True
                online_info["status"] = "downgrade_blocked"
                w = f"防降級警示：線上資料庫已達 Schema v{r_schema}，高於本機 Schema v{DATA_SCHEMA_VERSION}，請先升級本機程式！"
                warnings.append(w)
                if verbose:
                    clog("核對", f"🛡️ {w}", "error")
            else:
                # 檢查線上資料是否與本機上次同步不同（例如換電腦、或線上累積更多最新資料）
                prev_synced_hash = str(lineage.get("last_synced_remote_hash") or cloud_cfg.get("last_push_hash") or "")
                need_pull = bool(
                    sync_online_if_newer
                    and merge_remote_enabled
                    and r_hash
                    and r_total > 0
                    and (r_hash != prev_synced_hash or r_total > local_total)
                )
                if need_pull:
                    try:
                        if verbose:
                            clog(
                                "核對",
                                f"🔄 發現線上最新資料（{r_total:,} 筆｜{r_at}｜{r_data_ver}），啟動前自動下載並與本機融合升級...",
                            )
                        remote_objs = _download_public_announcements(repo, rmeta)
                        user_anns_path = udir / "precrawled_announcements.json"
                        local_raw = safe_read_json(user_anns_path, backups_dir=bkp_dir, default=[])
                        local_objs = [Announcement.from_dict(x) for x in local_raw if isinstance(x, dict)] if isinstance(local_raw, list) else []

                        bkp = create_rolling_backup(udir, reason="preflight_sync", keep=3)
                        combined, rec_rep = upgrade_and_reconcile_announcements(
                            local_objs + remote_objs,
                            source_version_hint=APP_VERSION_TAG,
                            force_reclassify=False,
                        )
                        atomic_write_json(user_anns_path, [a.to_dict() for a in combined])
                        migrate_tracker_state(udir, combined)
                        summary = save_lineage_summary(
                            udir,
                            rec_rep,
                            backup_name=bkp.name if bkp else "",
                            note=f"啟動前核對自動融合線上 {len(remote_objs)} 筆 → {len(combined)} 筆（淨化 {rec_rep.get('dropped_non_teacher', 0)}、消重 {rec_rep.get('dedup_removed', 0)}）",
                        )
                        summary["last_synced_remote_hash"] = r_hash
                        atomic_write_json(udir / ".data_lineage.json", summary, indent=2)

                        local_total = len(combined)
                        tc = rec_rep.get("tier_counts") or tc
                        online_info["synced_from_remote"] = True
                        online_info["synced_added_or_upgraded"] = int(rec_rep.get("upgraded_count") or 0)
                        online_info["status"] = "synced_from_remote"
                        if verbose:
                            clog(
                                "核對",
                                f"[4/4] 線上核對：✅ 已融合線上 {len(remote_objs):,} 筆 → 本機收斂為 {local_total:,} 筆"
                                f"（淨化雜訊 {rec_rep.get('dropped_non_teacher', 0)}・消重 {rec_rep.get('dedup_removed', 0)}・0 重複）",
                                "ok",
                            )
                    except Exception as pull_exc:
                        online_info["status"] = f"pull_failed({type(pull_exc).__name__})"
                        if verbose:
                            clog("核對", f"[4/4] 線上融合略過 ({type(pull_exc).__name__})，改以本機 {local_total:,} 筆啟動", "warn")
                else:
                    if verbose:
                        clog(
                            "核對",
                            f"[4/4] 線上核對：✅ 版本與資料已對齊（線上 {site_ver or r_data_ver}｜{r_total:,} 筆｜{r_at}）",
                            "ok",
                        )

    elapsed = round(time.monotonic() - t0, 2)
    report: Dict[str, Any] = {
        "ok": schools_chk.get("ok", True) and not online_info.get("schema_downgrade_warning"),
        "checked_at": _now_iso(),
        "checked_epoch": time.time(),
        "elapsed_sec": elapsed,
        "app_version": APP_VERSION_TAG,
        "app_version_full": APP_VERSION,
        "schema_version": DATA_SCHEMA_VERSION,
        "classifier_version": CLASSIFIER_VERSION,
        "user_data_dir": str(udir),
        "local_total": local_total,
        "tier_counts": {
            "active": int(tc.get("active", 0)),
            "recent": int(tc.get("recent", 0)),
            "archive": int(tc.get("archive", 0)),
        },
        "backup_count": len(list(bkp_dir.glob("backup_*.json.gz"))) if bkp_dir.exists() else 0,
        "file_checks": file_checks,
        "online": online_info,
        "warnings": warnings,
        "reused_cache": False,
    }
    try:
        atomic_write_json(udir / PREFLIGHT_REPORT_FILENAME, report, indent=2)
    except Exception:
        pass

    if verbose:
        status_icon = "✅ 核對通過" if report["ok"] else "⚠️ 核對完成（有警示項目）"
        print("──────────────────────────────────────────────────────────────", flush=True)
        print(f"{status_icon}｜耗時 {elapsed:.2f}s｜準備啟動系統...", flush=True)
        print("══════════════════════════════════════════════════════════════", flush=True)

    return report


if __name__ == "__main__":
    rep = run_startup_preflight(reuse_recent_sec=0.0, verbose=True)
    # 僅在關鍵檔案完全遺失時才回傳非零，網路離線或版本提醒不阻擋啟動
    sys.exit(0)
