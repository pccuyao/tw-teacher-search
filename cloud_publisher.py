#!/usr/bin/env python3
"""
本機端 → GitHub 公開檢視網站 自動／手動推播模組（v5.5）。

設計原則：
1. 本機設定獨立保存在 `data/cloud_sync.json`（已列入 .gitignore，絕不會上傳至公開倉庫）。
2. 與本機 Webhook 推播完全獨立運作（各自例外隔離，互不影響）。
3. 透過 GitHub Git Data API（Blobs -> Tree -> Commit -> Ref）一次原子提交
   `cloud_site/data/announcements.json.gz` 與 `cloud_site/data/meta.json`，
   觸發 GitHub Pages 約 30 秒內自動更新公開檢視端。
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from cloud_export import export_cloud_dataset

APP_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = APP_DIR / "data" / "cloud_sync.json"

DEFAULT_CLOUD_CONFIG: Dict[str, Any] = {
    "repo": "pccuyao/tw-teacher-search",
    "branch": "main",
    "prefix": "cloud_site/data",
    "token": "",
    "auto_publish_on_watch": False,       # 定時增量監視有新變動時自動推送至 GitHub
    "auto_publish_on_full_crawl": False,  # 全面爬取完成時自動推送至 GitHub
    "push_even_if_unchanged": False,      # 若為 True，即使本輪無新變動也更新線上時間戳
    "last_push_at": "",
    "last_push_sha": "",
    "last_push_ok": None,
    "last_push_msg": "",
    "last_push_count": 0,
}


def load_cloud_config(config_path: Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CLOUD_CONFIG)
    if config_path.exists():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    return cfg


def save_cloud_config(updates: Dict[str, Any], config_path: Path = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    cfg = load_cloud_config(config_path)
    for k, v in updates.items():
        if k not in DEFAULT_CLOUD_CONFIG:
            continue
        # 若前端送回空 token 但原本已存有 token，保留原 token（明確要清除須用 clear_token=True）
        if k == "token" and (v is None or str(v).strip() == ""):
            continue
        cfg[k] = v
    if updates.get("clear_token"):
        cfg["token"] = ""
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
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def public_cloud_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """回傳供前端顯示的安全設定（不外洩明文 Token，只顯示是否已儲存與末 4 碼）。"""
    tok = str(cfg.get("token") or "").strip()
    out = dict(cfg)
    out.pop("token", None)
    out["has_token"] = bool(tok)
    out["token_hint"] = f"****{tok[-4:]}" if len(tok) >= 8 else ("已設定" if tok else "")
    repo = out.get("repo") or ""
    if "/" in repo:
        owner, name = repo.split("/", 1)
        out["public_url"] = f"https://{owner}.github.io/{name}/"
    else:
        out["public_url"] = ""
    return out


async def publish_announcements_to_github(
    anns_dicts: List[dict],
    update_note: str = "",
    updated_by: str = "local-watch",
    cfg_override: Optional[Dict[str, Any]] = None,
    config_path: Path = DEFAULT_CONFIG_PATH,
    data_dir: Path = APP_DIR / "data",
    out_dir: Path = APP_DIR / "cloud_site" / "data",
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    將目前本機資料庫匯出並原子推送至 GitHub 公開網站倉庫。
    回傳 (ok, status_message, details_dict)。永不拋出未捕捉例外，確保不影響本機監視或 Webhook。
    """
    cfg = load_cloud_config(config_path)
    if cfg_override:
        for k in ("repo", "branch", "prefix", "token"):
            if cfg_override.get(k):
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

    if not repo or "/" not in repo:
        return False, "未設定 GitHub 倉庫（格式：帳號/倉庫名稱）", {}
    if not token:
        return False, "未設定 GitHub Token", {}

    try:
        note = update_note.strip() or f"本機即時監視同步（共 {len(anns_dicts)} 筆公告）"
        meta = export_cloud_dataset(
            data_dir=data_dir,
            out_dir=out_dir,
            update_note=note,
            updated_by=updated_by,
            anns_override=anns_dicts,
        )

        anns_b64 = base64.b64encode((out_dir / "announcements.json.gz").read_bytes()).decode("ascii")
        meta_txt = (out_dir / "meta.json").read_text(encoding="utf-8")

        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        base_api = f"https://api.github.com/repos/{repo}"

        async with httpx.AsyncClient(timeout=35.0) as client:
            r_ref = await client.get(f"{base_api}/git/ref/heads/{branch}", headers=headers)
            if r_ref.status_code != 200:
                msg = f"讀取分支失敗 ({r_ref.status_code})"
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, config_path)
                return False, msg, {}
            parent_sha = r_ref.json()["object"]["sha"]

            r_pc = await client.get(f"{base_api}/git/commits/{parent_sha}", headers=headers)
            if r_pc.status_code != 200:
                msg = f"讀取前次提交失敗 ({r_pc.status_code})"
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, config_path)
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
                    save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, config_path)
                    return False, msg, {}
                blob_entries.append({"path": rel_path, "mode": "100644", "type": "blob", "sha": rb.json()["sha"]})

            rt = await client.post(
                f"{base_api}/git/trees",
                headers=headers,
                json={"base_tree": base_tree, "tree": blob_entries},
            )
            if rt.status_code not in (200, 201):
                msg = f"建立 Tree 失敗 ({rt.status_code})"
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, config_path)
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
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, config_path)
                return False, msg, {}
            new_sha = rc.json()["sha"]

            ru = await client.patch(
                f"{base_api}/git/refs/heads/{branch}",
                headers=headers,
                json={"sha": new_sha, "force": False},
            )
            if ru.status_code not in (200, 201):
                msg = f"更新分支失敗 ({ru.status_code})"
                save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, config_path)
                return False, msg, {}

        short_sha = new_sha[:7]
        now_s = time.strftime("%Y-%m-%d %H:%M:%S")
        ok_msg = f"已推送至 GitHub ({short_sha}・{meta['total_announcements']} 筆)"
        save_cloud_config(
            {
                "last_push_at": now_s,
                "last_push_sha": short_sha,
                "last_push_ok": True,
                "last_push_msg": ok_msg,
                "last_push_count": meta["total_announcements"],
            },
            config_path,
        )
        return True, ok_msg, {"commit_sha": short_sha, "meta": meta}
    except Exception as exc:
        msg = f"推送異常 ({type(exc).__name__}: {str(exc)[:80]})"
        try:
            save_cloud_config({"last_push_at": time.strftime("%Y-%m-%d %H:%M:%S"), "last_push_ok": False, "last_push_msg": msg}, config_path)
        except Exception:
            pass
        return False, msg, {}
