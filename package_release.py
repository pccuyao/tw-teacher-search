#!/usr/bin/env python3
"""
統一版號打包腳本：
自動讀取 scraper/version.py 的 APP_VERSION_TAG（例：v5.6），
產出帶版號的：
  - tw_teacher_scraper_gui_<VER>.zip
  - tw_teacher_search_full_<VER>.html
（並同步輸出不含版號的相容別名供舊腳本引用。）
"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

from build_standalone_web import build as build_standalone
from cloud_export import export_cloud_dataset
from scraper.version import APP_VERSION, APP_VERSION_TAG

APP_DIR = Path(__file__).resolve().parent
WORKSPACE_DIR = APP_DIR.parent

EXCLUDE_DIRS = {
    "__pycache__", ".git", ".pytest_cache", "build", "dist",
    "node_modules", ".venv", "venv", "scratch", "macos_bundle",
}
EXCLUDE_EXTS = {".pyc", ".pyo", ".dmg", ".log", ".tmp", ".bak"}


def package_all(artifact_dir: Path | None = None) -> dict:
    meta = export_cloud_dataset(
        update_note=f"{APP_VERSION_TAG} 初始版本資料集",
        updated_by=f"release-{APP_VERSION_TAG}",
    )
    build_standalone()

    zip_ver = WORKSPACE_DIR / f"tw_teacher_scraper_gui_{APP_VERSION_TAG}.zip"
    zip_latest = WORKSPACE_DIR / "tw_teacher_scraper_gui.zip"
    html_ver = WORKSPACE_DIR / f"tw_teacher_search_full_{APP_VERSION_TAG}.html"
    html_latest = WORKSPACE_DIR / "tw_teacher_search_full.html"

    count = 0
    root_folder = f"tw_teacher_scraper_gui_{APP_VERSION_TAG}"
    with zipfile.ZipFile(zip_ver, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(APP_DIR.rglob("*")):
            if p.is_dir():
                continue
            rel = p.relative_to(APP_DIR)
            if any(part in EXCLUDE_DIRS for part in rel.parts):
                continue
            if p.suffix.lower() in EXCLUDE_EXTS:
                continue
            if rel.name == "cloud_sync.json" or rel.name.startswith(("tmp_", "test_")):
                continue
            zf.write(p, arcname=f"{root_folder}/{rel.as_posix()}")
            count += 1

    shutil.copy2(zip_ver, zip_latest)
    if html_latest.exists():
        shutil.copy2(html_latest, html_ver)

    if artifact_dir and artifact_dir.exists():
        shutil.copy2(zip_ver, artifact_dir / zip_ver.name)
        if html_ver.exists():
            shutil.copy2(html_ver, artifact_dir / html_ver.name)

    return {
        "version": APP_VERSION,
        "tag": APP_VERSION_TAG,
        "files_in_zip": count,
        "zip_path": str(zip_ver),
        "zip_mb": round(zip_ver.stat().st_size / 1024 / 1024, 2),
        "html_path": str(html_ver),
        "html_kb": round(html_ver.stat().st_size / 1024, 1) if html_ver.exists() else 0,
        "meta_hash": meta.get("data_hash", ""),
    }


if __name__ == "__main__":
    import json

    art = Path("/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/f487f2b8-d75a-4f84-84df-6303017fd6ac")
    info = package_all(art if art.exists() else None)
    print(json.dumps(info, ensure_ascii=False, indent=2))
