#!/usr/bin/env python3
"""
本機端（OS AppData 永久儲存）→ GitHub 純靜態檢視網站 自動／手動推播模組（v5.7）。

核心設計：
1. 金鑰與推播設定永久保存於系統使用者資料夾（Windows `%APPDATA%\\TWTeacherSearch\\cloud_sync.json`、
   macOS `~/Library/Application Support/TWTeacherSearch/cloud_sync.json`），跨版本升級免重填，
   且於 macOS/Linux 自動設定僅本人可讀寫（chmod 0600）。
2. 與本機 Webhook 推播完全獨立運作（各自例外隔離，互不影響）。
3. **線上／線下雙向嚴謹驗證與去重**：
   - 推送前先以 `strict_deduplicate_announcements()` 嚴謹正規化 URL（http/https/www/雜訊參數）
     與「縣市＋標準校名＋語意標題」，徹底消除重複。
   - 若啟用 `merge_with_remote`（預設開啟），會先讀取線上 GitHub 最新 `meta.json`；
     若線上存在他機推播的新資料，先下載並與本機做嚴謹雙向去重合併（本機較豐富欄位優先），
     確保跨電腦、跨版本皆 **0 重複**！
   - 比對最終壓縮檔 `data_hash`：若與線上完全相同（且未強制推送），自動略過重複 Commit！
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from cloud_export import export_cloud_dataset
from scraper.app_paths import get_cloud_sync_path, get_user_data_dir
from scraper.classifier import compute_confidence
from scraper.console_logger import clog
from scraper.dedup import strict_deduplicate_announcements
from scraper.models import Announcement

APP_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = get_cloud_sync_path()

DEFAULT_CLOUD_CONFIG: Dict[str, Any] = {
    "repo": "pccuyao/tw-teacher-search",
    "branch": "main",
    "prefix": "cloud_site/data",
    "token": "",
    "auto_publish_on_watch": False,       # 定時增量監視有新變動時自動推送至 GitHub
    "auto_publish_on_full_crawl": False,  # 全面爬取完成時自動推送至 GitHub
    "auto_publish_schedule_enabled": False,  # 啟用「獨立定時」自動推送至 GitHub（與本機 Webhook / 增量掃描各自計時）
    "publish_interval_minutes": 60,       # GitHub 獨立定時推播間隔（分鐘，5~1440）
    "push_even_if_unchanged": False,      # 若為 True，即使本輪無新變動也更新線上時間戳
    "merge_with_remote": True,            # 推送前先驗證並合併線上獨有資料＋嚴格去重（防止多機／跨版重複）
    "last_push_at": "",
    "last_push_sha": "",
    "last_push_hash": "",
    "last_push_ok": None,
    "last_push_msg": "",
    "last_push_count": 0,
    "last_dedup_removed": 0,
}

_USER_CONFIG_KEYS = {
    "repo",
    "branch",
    "prefix",
    "token",
    "clear_token",
    "auto_publish_on_watch",
    "auto_publish_on_full_crawl",
    "auto_publish_schedule_enabled",
    "publish_interval_minutes",
    "push_even_if_unchanged",
    "merge_with_remote",
}


def _chmod_owner_only(path: Path) -> None:
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass


def load_cloud_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    path = config_path or get_cloud_sync_path()
    cfg = dict(DEFAULT_CLOUD_CONFIG)
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    try:
        cfg["publish_interval_minutes"] = max(5, min(int(cfg.get("publish_interval_minutes") or 60), 1440))
    except Exception:
        cfg["publish_interval_minutes"] = 60
    return cfg


def save_cloud_config(updates: Dict[str, Any], config_path: Optional[Path] = None) -> Dict[str, Any]:
    path = config_path or get_cloud_sync_path()
    cfg = load_cloud_config(path)
    for k, v in updates.items():
        if k not in DEFAULT_CLOUD_CONFIG:
            continue
        if k == "token" and (v is None or str(v).strip() == ""):
            continue
        cfg[k] = v
    if updates.get("clear_token"):
        cfg["token"] = ""
        cfg["auto_publish_schedule_enabled"] = False
    cfg["repo"] = (
        str(cfg.get("repo") or "")
        .strip()
        .replace("https://github.com/", "")
        .replace("http://github.com/", "")
        .removesuffix(".git")
        .strip("/")
    )
    cfg["branch"] = str(cfg.get("branch") or "main").strip() or "main"
    cfg["prefix"] = str(cfg.get("prefix") or "cloud_site/data").strip().strip("/") or "cloud_site/data"
    try:
        cfg["publish_interval_minutes"] = max(5, min(int(cfg.get("publish_interval_minutes") or 60), 1440))
    except Exception:
        cfg["publish_interval_minutes"] = 60
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    _chmod_owner_only(path)
    if any(k in _USER_CONFIG_KEYS for k in updates.keys()):
        tok_state = "已儲存金鑰" if str(cfg.get("token") or "").strip() else "未設定金鑰"
        sched_lbl = (
            f"開(每{cfg['publish_interval_minutes']}分)"
            if cfg.get("auto_publish_schedule_enabled")
            else "關"
        )
        clog(
            "GitHub",
            f"💾 已更新本機永久推播設定（repo={cfg['repo']}@{cfg['branch']}｜{tok_state}｜"
            f"獨立定時推={sched_lbl}｜增量自動推={'開' if cfg.get('auto_publish_on_watch') else '關'}｜"
            f"全爬自動推={'開' if cfg.get('auto_publish_on_full_crawl') else '關'}｜"
            f"雙向去重={'開' if cfg.get('merge_with_remote', True) else '關'}）",
            "ok",
        )
    return cfg


def public_cloud_config(cfg: Dict[str, Any], user_data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """回傳供前端顯示的安全設定（不外洩明文 Token，附帶本機永久儲存資料夾路徑）。"""
    tok = str(cfg.get("token") or "").strip()
    out = dict(cfg)
    out.pop("token", None)
    out["has_token"] = bool(tok)
    out["token_hint"] = f"****{tok[-4:]}" if len(tok) >= 8 else ("已設定" if tok else "")
    out["user_data_dir"] = str(user_data_dir or get_user_data_dir())
    repo = out.get("repo") or ""
    if "/" in repo:
        owner, name = repo.split("/", 1)
        out["public_url"] = f"https://{owner}.github.io/{name}/"
    else:
        out["public_url"] = ""
    return out


def _compact_row_to_announcement(r: list) -> Optional[Announcement]:
    """將雲端 20 欄精簡陣列還原為 Announcement 物件，供線上／線下嚴格去重合併使用。"""
    if not isinstance(r, list) or len(r) < 10 or not r[8]:
        return None
    atts = []
    if len(r) > 15 and isinstance(r[15], list):
        for item in r[15]:
            if isinstance(item, list) and len(item) >= 2 and item[1]:
                atts.append({"name": str(item[0]), "url": str(item[1])})
    snippet = str(r[13]) if len(r) > 13 and r[13] else ""
    pdf_txt = str(r[14]) if len(r) > 14 and r[14] else ""
    return Announcement(
        city=str(r[0] or ""),
        levels=[x for x in str(r[1] or "").split("/") if x],
        ownership=str(r[2] or ""),
        school_name="" if str(r[3] or "") == "(詳公告)" else str(r[3] or ""),
        school_url=str(r[4] or ""),
        recruit_types=[x for x in str(r[5] or "").split("/") if x],
        semesters=[x for x in str(r[6] or "").split(",") if x],
        published_date=str(r[7] or ""),
        title=str(r[8] or ""),
        url=str(r[9] or ""),
        cms_detected=str(r[10] or ""),
        is_result_notice=bool(r[11]) if len(r) > 11 else False,
        is_kindergarten=bool(r[12]) if len(r) > 12 else False,
        snippet=snippet,
        body_text=snippet,
        body_fetched=len(snippet) >= 120,
        pdf_text=pdf_txt,
        pdf_fetched=bool(pdf_txt),
        attachment_urls=atts,
        confidence_grade=str(r[16] or "") if len(r) > 16 else "",
        confidence_score=int(r[17] or 0) if len(r) > 17 else 0,
        freshness_status=str(r[19] or "recent") if len(r) > 19 else "recent",
    )


async def _fetch_remote_state(
    client: httpx.AsyncClient,
    base_api: str,
    branch: str,
    prefix: str,
    headers: Dict[str, str],
    need_rows: bool,
) -> Tuple[str, List[Announcement]]:
    """讀取線上 GitHub 目前的 meta.json data_hash，必要時讀取線上 announcements.json.gz 供雙向去重。"""
    remote_hash = ""
    remote_anns: List[Announcement] = []
    try:
        rm = await client.get(
            f"{base_api}/contents/{prefix}/meta.json",
            params={"ref": branch},
            headers=headers,
        )
        if rm.status_code == 200:
            raw_m = base64.b64decode(rm.json().get("content") or "")
            m_obj = json.loads(raw_m.decode("utf-8"))
            remote_hash = str(m_obj.get("data_hash") or "")
    except Exception:
        return "", []

    if need_rows and remote_hash:
        try:
            ra = await client.get(
                f"{base_api}/contents/{prefix}/announcements.json.gz",
                params={"ref": branch},
                headers={**headers, "Accept": "application/vnd.github.raw+json"},
            )
            if ra.status_code == 200 and ra.content:
                raw_bytes = gzip.decompress(ra.content) if ra.content[:2] == b"\x1f\x8b" else ra.content
                rows = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(rows, list):
                    for r in rows:
                        ann = _compact_row_to_announcement(r)
                        if ann is not None:
                            remote_anns.append(ann)
        except Exception:
            pass
    return remote_hash, remote_anns


async def publish_announcements_to_github(
    anns_dicts: List[dict],
    update_note: str = "",
    updated_by: str = "local-watch",
    cfg_override: Optional[Dict[str, Any]] = None,
    config_path: Optional[Path] = None,
    data_dir: Path = APP_DIR / "data",
    out_dir: Optional[Path] = None,
    force_push: bool = False,
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    將本機資料庫經過「線上／線下嚴格去重與雜湊驗證」後原子推送至 GitHub 純靜態網站：
    - 嚴格雙鍵去重（正規化網址鍵＋縣市標準校名語意標題鍵）
    - 若啟用 merge_with_remote 且線上存在他機推播之差異版本，自動先合併去重再推送
    - 若最終壓縮內容與線上 data_hash 完全一致（且非 force_push），自動略過冗餘提交
    回傳 (ok, status_message, details_dict)。永不拋出未捕捉例外，確保不影響本機監視或 Webhook。
    """
    cpath = config_path or get_cloud_sync_path()
    eff_out = out_dir or (get_user_data_dir() / "cloud_export_cache")
    cfg = load_cloud_config(cpath)
    if cfg_override:
        for k in ("repo", "branch", "prefix", "token", "merge_with_remote"):
            if k in cfg_override and cfg_override[k] not in (None, ""):
                cfg[k] = cfg_override[k]

    repo = (
        str(cfg.get("repo") or "")
        .strip()
        .replace("https://github.com/", "")
        .replace("http://github.com/", "")
        .removesuffix(".git")
        .strip("/")
    )
    branch = str(cfg.get("branch") or "main").strip() or "main"
    prefix = str(cfg.get("prefix") or "cloud_site/data").strip().strip("/") or "cloud_site/data"
    token = str(cfg.get("token") or "").strip()
    merge_remote = bool(cfg.get("merge_with_remote", True))

    if not repo or "/" not in repo:
        clog("GitHub", "⚠️ 略過推送：未設定 GitHub 倉庫（格式：帳號/倉庫名稱）", "warn")
        return False, "未設定 GitHub 倉庫（格式：帳號/倉庫名稱）", {}
    if not token:
        clog("GitHub", "⚠️ 略過推送：未設定 GitHub Token", "warn")
        return False, "未設定 GitHub Token", {}

    t0 = time.monotonic()
    try:
        valid_fields = set(Announcement.__dataclass_fields__.keys())
        local_objs = [
            Announcement(**{k: v for k, v in d.items() if k in valid_fields})
            for d in anns_dicts
            if isinstance(d, dict)
        ]
        clog(
            "GitHub",
            f"☁️ 開始推送至 {repo} ({branch})｜觸發來源：{updated_by}｜本機輸入 {len(local_objs)} 筆"
            + ("（強制推送）" if force_push else ""),
        )

        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        base_api = f"https://api.github.com/repos/{repo}"

        async with httpx.AsyncClient(timeout=40.0) as client:
            # 1. 讀取線上最新 meta（若線上版本與本機上次推送不同且開啟 merge_with_remote，抓回做嚴格雙向去重）
            prev_pushed_hash = str(cfg.get("last_push_hash") or "")
            remote_hash, remote_objs = await _fetch_remote_state(
                client, base_api, branch, prefix, headers, need_rows=False
            )
            clog("GitHub", f"🔍 檢查線上版本：remote_hash={remote_hash or '首次部署'}｜本機上次={prev_pushed_hash or '無'}")
            merged_remote_cnt = 0
            if merge_remote and remote_hash and remote_hash != prev_pushed_hash:
                clog("GitHub", "🔄 偵測到線上版本與本機紀錄不同，下載線上資料庫進行雙向嚴格去重...")
                remote_hash, remote_objs = await _fetch_remote_state(
                    client, base_api, branch, prefix, headers, need_rows=True
                )
                merged_remote_cnt = len(remote_objs)
                clog("GitHub", f"📥 已讀取線上資料庫 {merged_remote_cnt} 筆，與本機 {len(local_objs)} 筆進行嚴謹校驗合併")

            # 2. 本機（＋線上獨有）執行嚴謹雙鍵去重與品質合併（本機較豐富欄位優先保留）
            combined_objs, dedup_stats = strict_deduplicate_announcements(local_objs + remote_objs)
            for a in combined_objs:
                a.confidence_score, a.confidence_grade = compute_confidence(a)
            combined_objs.sort(key=lambda x: (x.is_result_notice, x.is_kindergarten, x.city, x.school_name, x.title))

            dups_removed = int(dedup_stats.get("total_duplicates_removed") or 0)
            clog("GitHub", f"🛡️ 嚴格雙鍵去重完成：{len(combined_objs)} 筆唯一公告（消重 {dups_removed} 筆｜驗證 0 重複）")
            note = update_note.strip() or (
                f"本機嚴格驗證推播（共 {len(combined_objs)} 筆・去重 {dups_removed} 筆）"
            )
            meta = export_cloud_dataset(
                data_dir=data_dir,
                out_dir=eff_out,
                update_note=note,
                updated_by=updated_by,
                anns_override=[a.to_dict() for a in combined_objs],
            )
            clog(
                "GitHub",
                f"📦 壓縮匯出完成：announcements.json.gz ({meta.get('announcements_gz_kb', '?')} KB)｜hash={meta['data_hash']}",
            )

            # 3. 雜湊冪等檢查：若壓縮後資料庫與線上完全一致且非強制重推，直接略過冗餘 Commit
            if remote_hash and meta["data_hash"] == remote_hash and not force_push:
                now_s = time.strftime("%Y-%m-%d %H:%M:%S")
                same_msg = f"線上與本機資料完全一致（{len(combined_objs)} 筆・已驗證 0 重複，無需重推）"
                save_cloud_config(
                    {
                        "last_push_at": now_s,
                        "last_push_hash": remote_hash,
                        "last_push_ok": True,
                        "last_push_msg": same_msg,
                        "last_push_count": len(combined_objs),
                        "last_dedup_removed": dups_removed,
                    },
                    cpath,
                )
                clog("GitHub", f"⏭️ 線上與本機雜湊一致（{remote_hash}），驗證 0 重複，略過冗餘 Commit（耗時 {time.monotonic() - t0:.1f}s）", "ok")
                return True, same_msg, {
                    "skipped_identical": True,
                    "commit_sha": cfg.get("last_push_sha", ""),
                    "meta": meta,
                    "dedup_stats": dedup_stats,
                }

            anns_b64 = base64.b64encode((eff_out / "announcements.json.gz").read_bytes()).decode("ascii")
            meta_txt = (eff_out / "meta.json").read_text(encoding="utf-8")

            clog("GitHub", f"⬆️ 正在上傳 Blob ({prefix}/announcements.json.gz + meta.json) 並建立原子 Commit...")
            r_ref = await client.get(f"{base_api}/git/ref/heads/{branch}", headers=headers)
            if r_ref.status_code != 200:
                msg = f"讀取分支失敗 ({r_ref.status_code})"
                clog("GitHub", f"❌ {msg}", "error")
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, cpath)
                return False, msg, {}
            parent_sha = r_ref.json()["object"]["sha"]

            r_pc = await client.get(f"{base_api}/git/commits/{parent_sha}", headers=headers)
            if r_pc.status_code != 200:
                msg = f"讀取前次提交失敗 ({r_pc.status_code})"
                clog("GitHub", f"❌ {msg}", "error")
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, cpath)
                return False, msg, {}
            base_tree = r_pc.json()["tree"]["sha"]

            blob_entries = []
            for rel_path, content, enc in (
                (f"{prefix}/announcements.json.gz", anns_b64, "base64"),
                (f"{prefix}/meta.json", meta_txt, "utf-8"),
            ):
                rb = await client.post(
                    f"{base_api}/git/blobs",
                    headers=headers,
                    json={"content": content, "encoding": enc},
                )
                if rb.status_code not in (200, 201):
                    msg = f"上傳 {rel_path} 失敗 ({rb.status_code})"
                    clog("GitHub", f"❌ {msg}", "error")
                    save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, cpath)
                    return False, msg, {}
                blob_entries.append({"path": rel_path, "mode": "100644", "type": "blob", "sha": rb.json()["sha"]})

            rt = await client.post(
                f"{base_api}/git/trees",
                headers=headers,
                json={"base_tree": base_tree, "tree": blob_entries},
            )
            if rt.status_code not in (200, 201):
                msg = f"建立 Tree 失敗 ({rt.status_code})"
                clog("GitHub", f"❌ {msg}", "error")
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, cpath)
                return False, msg, {}

            rc = await client.post(
                f"{base_api}/git/commits",
                headers=headers,
                json={
                    "message": f"data: {note} ({meta['total_announcements']} notices)",
                    "tree": rt.json()["sha"],
                    "parents": [parent_sha],
                },
            )
            if rc.status_code not in (200, 201):
                msg = f"建立 Commit 失敗 ({rc.status_code})"
                clog("GitHub", f"❌ {msg}", "error")
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, cpath)
                return False, msg, {}
            new_sha = rc.json()["sha"]

            ru = await client.patch(
                f"{base_api}/git/refs/heads/{branch}",
                headers=headers,
                json={"sha": new_sha, "force": False},
            )
            if ru.status_code not in (200, 201):
                msg = f"更新分支失敗 ({ru.status_code})"
                clog("GitHub", f"❌ {msg}", "error")
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, cpath)
                return False, msg, {}

        short_sha = new_sha[:7]
        now_s = time.strftime("%Y-%m-%d %H:%M:%S")
        elapsed = time.monotonic() - t0
        remote_note = "・含線上雙向校驗" if merged_remote_cnt else ""
        ok_msg = f"已推送至 GitHub ({short_sha}・{meta['total_announcements']} 筆・消重 {dups_removed} 筆{remote_note})"
        save_cloud_config(
            {
                "last_push_at": now_s,
                "last_push_sha": short_sha,
                "last_push_hash": meta["data_hash"],
                "last_push_ok": True,
                "last_push_msg": ok_msg,
                "last_push_count": meta["total_announcements"],
                "last_dedup_removed": dups_removed,
            },
            cpath,
        )
        clog(
            "GitHub",
            f"✅ 推送成功！Commit {short_sha}（{meta['total_announcements']} 筆・耗時 {elapsed:.1f}s）→ GitHub Pages 約 30 秒生效",
            "ok",
        )
        return True, ok_msg, {
            "commit_sha": short_sha,
            "meta": meta,
            "dedup_stats": dedup_stats,
        }
    except Exception as exc:
        msg = f"推送異常 ({type(exc).__name__}: {str(exc)[:80]})"
        clog("GitHub", f"❌ {msg}（耗時 {time.monotonic() - t0:.1f}s）", "error")
        try:
            save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, cpath)
        except Exception:
            pass
        return False, msg, {}
