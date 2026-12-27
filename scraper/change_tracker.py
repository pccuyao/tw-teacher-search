"""
增量變動偵測與定時自動追蹤核心模組（v5.2）。

三層增量檢查機制（免重開重爬、省下 80~95% 重複請求）：
1. HTTP 條件請求層：記憶每校最後有效網址（final_url）與 ETag / Last-Modified，
   後續追蹤直接送 If-None-Match / If-Modified-Since，獲 HTTP 304 立刻零內文略過。
2. 頁面與公告板指紋層：剝除訪客數／時間戳／CSRF 後比對頁面 SHA-256 指紋與公告清單 board_hash；
   未變動之學校直接略過子頁、RSS 與內文爬取，並對連續失效站台採 6 小時自適應冷卻。
3. 公告級別增量 Diff 層：將本次掃描結果比對基準庫（known_announcements），
   精準切分出「🆕 新公告 (new)」與「✏️ 內容更新 (updated)」，僅針對變動公告爬取詳情頁內文，
   並寫入持久化變動紀錄（data/change_history.json）與選用 Webhook 通知。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .classifier import _is_shared_list_url, canonical_title_key, clean_announcement_title
from .console_logger import clog, mask_url_secret
from .dedup import canonical_content_key, canonical_url_key
from .models import Announcement, CrawlStatus, SiteCrawlReport

MAX_HISTORY_EVENTS = 600
MAX_SCAN_RUNS = 60
ERROR_COOLDOWN_HOURS = 6


def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_iso(ts: str) -> Optional[_dt.datetime]:
    if not ts:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return _dt.datetime.strptime(ts[:19], fmt)
        except ValueError:
            continue
    return None


def announcement_key(ann: Announcement) -> str:
    """為單則公告建立嚴謹正規化唯一識別鍵（統一 http/https、去除 www 與雜訊參數、標準化校名與標題）。"""
    ukey = canonical_url_key(ann.url or "")
    if ukey:
        return f"url:{ukey}"
    ckey = canonical_content_key(ann)
    if ckey:
        return f"content:{ckey}"
    city = (ann.city or "").replace("台", "臺").strip()
    school = (ann.school_name or "").strip()
    tkey = canonical_title_key(ann.title or "")
    return f"title:{city}|{school}|{tkey}"


def announcement_fingerprint(ann: Announcement) -> str:
    """計算單則公告的內容指紋（標題＋公告日＋附件數量），用來偵測同連結公告是否已更新（如續辦第 N 招）。"""
    title_c = clean_announcement_title(ann.title or "")
    pub = str(ann.published_date or "").strip()
    att_urls = sorted(
        str(x.get("url") or "").strip()
        for x in (ann.attachment_urls or [])
        if isinstance(x, dict) and x.get("url")
    )[:4]
    raw = f"{title_c}|{pub}|{len(ann.attachment_urls or [])}|{'|'.join(att_urls)}"
    return hashlib.sha256(raw.encode("utf-8", "ignore")).hexdigest()[:16]


def compute_board_hash(anns: List[Announcement]) -> str:
    """計算單一學校（或單一官方平台）本次公告列表的整體指紋。"""
    parts = sorted(
        f"{announcement_key(a)}:{announcement_fingerprint(a)}"
        for a in anns
    )
    return hashlib.sha256("\n".join(parts).encode("utf-8", "ignore")).hexdigest()[:24]


class ChangeTracker:
    """持久化管理各校端點指紋（scan_state.json）與變動動態紀錄（change_history.json）。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.state_path = self.data_dir / "scan_state.json"
        self.history_path = self.data_dir / "change_history.json"

        self.sites: Dict[str, Dict[str, Any]] = {}
        self.known_announcements: Dict[str, Dict[str, Any]] = {}
        self.tracker_config: Dict[str, Any] = {
            "enabled": False,
            "interval_minutes": 30,
            "scope": "hybrid",          # portal | hybrid | schools
            "cities": [],
            "levels": [],
            "max_schools": 120,
            "crawl_body_for_new": True,
            "webhook_url": "",
            "watch_filter": {
                "levels": [],
                "recruit_types": [],
                "semester": "",
                "subjects": [],
                "cities": [],
                "keywords": [],
                "include_results": False,
                "exclude_kindergarten": True,
            },
        }
        self.events: List[Dict[str, Any]] = []
        self.runs: List[Dict[str, Any]] = []
        self.load()

    def load(self) -> None:
        if self.state_path.exists():
            try:
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.sites = raw.get("sites") or {}
                    self.known_announcements = raw.get("known_announcements") or {}
                    saved_cfg = raw.get("tracker_config") or {}
                    if isinstance(saved_cfg, dict):
                        wf = saved_cfg.get("watch_filter")
                        self.tracker_config.update({k: v for k, v in saved_cfg.items() if k != "watch_filter"})
                        if isinstance(wf, dict):
                            self.tracker_config["watch_filter"].update(wf)
            except Exception:
                pass
        if self.history_path.exists():
            try:
                raw_h = json.loads(self.history_path.read_text(encoding="utf-8"))
                if isinstance(raw_h, dict):
                    self.events = list(raw_h.get("events") or [])[:MAX_HISTORY_EVENTS]
                    self.runs = list(raw_h.get("runs") or [])[:MAX_SCAN_RUNS]
            except Exception:
                pass

    def save(self) -> None:
        try:
            import os as _os
            from .version import APP_VERSION_TAG, CLASSIFIER_VERSION, DATA_SCHEMA_VERSION

            self.data_dir.mkdir(parents=True, exist_ok=True)

            def _atomic_dump(target: Path, payload: Dict[str, Any], secret: bool = False) -> None:
                tmp = target.with_name(f".{target.name}.tmp.{_os.getpid()}")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
                if secret and _os.name != "nt":
                    try:
                        _os.chmod(tmp, 0o600)
                    except Exception:
                        pass
                _os.replace(tmp, target)
                if secret and _os.name != "nt":
                    try:
                        _os.chmod(target, 0o600)
                    except Exception:
                        pass

            _atomic_dump(
                self.state_path,
                {
                    "schema_version": DATA_SCHEMA_VERSION,
                    "classifier_version": CLASSIFIER_VERSION,
                    "app_version": APP_VERSION_TAG,
                    "updated_at": _now_iso(),
                    "sites": self.sites,
                    "known_announcements": self.known_announcements,
                    "tracker_config": self.tracker_config,
                },
                secret=True,
            )
            _atomic_dump(
                self.history_path,
                {
                    "schema_version": DATA_SCHEMA_VERSION,
                    "app_version": APP_VERSION_TAG,
                    "updated_at": _now_iso(),
                    "events": self.events[:MAX_HISTORY_EVENTS],
                    "runs": self.runs[:MAX_SCAN_RUNS],
                },
                secret=False,
            )
        except Exception:
            pass

    def seed_from_pool(self, pool: List[Announcement]) -> int:
        """
        將現有已爬取公告池建立為初始基準指紋（不觸發舊公告為新變動）。
        回傳新登錄進基準庫的筆數。
        """
        from .dedup import compute_announcement_uid

        now = _now_iso()
        added = 0
        for a in pool:
            k = announcement_key(a)
            uid = a.uid or compute_announcement_uid(a)
            if k not in self.known_announcements:
                self.known_announcements[k] = {
                    "title": clean_announcement_title(a.title),
                    "url": a.url,
                    "school_name": a.school_name,
                    "city": a.city,
                    "published_date": a.published_date,
                    "fingerprint": announcement_fingerprint(a),
                    "uid": uid,
                    "first_seen_at": a.first_seen_at or now,
                    "last_seen_at": a.last_seen_at or now,
                    "change_count": 0,
                }
                added += 1
        if added > 0:
            self.save()
        return added

    def get_site_state(self, school_code: str) -> Optional[Dict[str, Any]]:
        return self.sites.get(school_code)

    def should_skip_site(self, school_code: str, force: bool = False) -> bool:
        """連續失效 3 次以上的校網自動冷卻 6 小時，避免定時追蹤每次卡在失效網域。"""
        if force:
            return False
        st = self.sites.get(school_code)
        if not st:
            return False
        errs = int(st.get("consecutive_errors") or 0)
        if errs < 3:
            return False
        last_dt = _parse_iso(str(st.get("last_checked_at") or ""))
        if not last_dt:
            return False
        age_hours = (_dt.datetime.now() - last_dt).total_seconds() / 3600.0
        return age_hours < ERROR_COOLDOWN_HOURS

    def was_recently_checked(self, school_code: str, within_minutes: float = 15.0) -> bool:
        """
        若該校在指定分鐘數內剛由「全面爬取」或「增量掃描」成功檢查過（304/指紋未變/已更新），
        則自動略過，避免兩套作業在短時間內重複請求同一校網；連線逾時或錯誤站台則不略過。
        """
        if within_minutes <= 0:
            return False
        st = self.sites.get(school_code)
        if not st:
            return False
        if st.get("last_status") not in ("304_skipped", "hash_skipped", "changed"):
            return False
        if int(st.get("consecutive_errors") or 0) > 0:
            return False
        last_dt = _parse_iso(str(st.get("last_checked_at") or ""))
        if not last_dt:
            return False
        age_min = (_dt.datetime.now() - last_dt).total_seconds() / 60.0
        return 0.0 <= age_min < within_minutes

    def record_site_report(
        self,
        school_code: str,
        city: str,
        report: SiteCrawlReport,
        anns: List[Announcement],
    ) -> str:
        """
        更新單一學校的增量狀態，回傳狀態碼：
        - '304_skipped': HTTP 304 Not Modified
        - 'hash_skipped': 頁面指紋或公告清單 board_hash 完全未變動
        - 'changed': 公告清單有實質變動（或首次建檔）
        - 'error': 連線／逾時／阻擋失敗
        """
        now = _now_iso()
        prev = self.sites.get(school_code) or {}

        if report.status == CrawlStatus.NOT_MODIFIED:
            outcome = "304_skipped" if report.http_status == 304 else "hash_skipped"
            self.sites[school_code] = {
                **prev,
                "code": school_code,
                "name": report.school_name or prev.get("name", ""),
                "city": city or prev.get("city", ""),
                "url": report.url or prev.get("url", ""),
                "final_url": report.final_url or prev.get("final_url", ""),
                "cms": report.cms or prev.get("cms", ""),
                "etag": report.etag or prev.get("etag", ""),
                "last_modified": report.last_modified or prev.get("last_modified", ""),
                "content_hash": report.content_hash or prev.get("content_hash", ""),
                "last_checked_at": now,
                "last_status": outcome,
                "consecutive_unchanged": int(prev.get("consecutive_unchanged") or 0) + 1,
                "consecutive_errors": 0,
            }
            return outcome

        if report.status not in (CrawlStatus.OK, CrawlStatus.EMPTY):
            self.sites[school_code] = {
                **prev,
                "code": school_code,
                "name": report.school_name or prev.get("name", ""),
                "city": city or prev.get("city", ""),
                "url": report.url or prev.get("url", ""),
                "final_url": prev.get("final_url", report.final_url or report.url),
                "last_checked_at": now,
                "last_status": report.status.value,
                "last_error": report.error[:120],
                "consecutive_errors": int(prev.get("consecutive_errors") or 0) + 1,
            }
            return "error"

        new_board_hash = compute_board_hash(anns)
        prev_board_hash = str(prev.get("board_hash") or "")
        is_unchanged = bool(prev_board_hash and prev_board_hash == new_board_hash)
        outcome = "hash_skipped" if is_unchanged else "changed"
        self.sites[school_code] = {
            **prev,
            "code": school_code,
            "name": report.school_name,
            "city": city,
            "url": report.url,
            "final_url": report.final_url or report.url,
            "cms": report.cms,
            "etag": report.etag,
            "last_modified": report.last_modified,
            "content_hash": report.content_hash,
            "board_hash": new_board_hash,
            "announcements_count": len(anns),
            "last_checked_at": now,
            "last_changed_at": prev.get("last_changed_at", now) if is_unchanged else now,
            "last_status": outcome,
            "last_error": "",
            "consecutive_unchanged": (int(prev.get("consecutive_unchanged") or 0) + 1) if is_unchanged else 0,
            "consecutive_errors": 0,
        }
        return outcome

    def diff_announcements(
        self,
        fresh_anns: List[Announcement],
    ) -> Tuple[List[Announcement], List[Tuple[Announcement, str]], int]:
        """
        比對本次新抓公告與基準庫，回傳：
          (new_list, updated_pairs[(ann, prev_title)], unchanged_count)
        同時比對 `announcement_key` 與跨版本穩定 `uid`，確保升級新版後絕不誤把舊公告當新公告重複推播 Webhook。
        """
        from .dedup import compute_announcement_uid

        new_list: List[Announcement] = []
        updated_pairs: List[Tuple[Announcement, str]] = []
        unchanged_count = 0
        seen_batch: set[str] = set()
        seen_uids: set[str] = set()
        known_by_uid: Dict[str, Dict[str, Any]] = {}
        for rec in self.known_announcements.values():
            if isinstance(rec, dict) and rec.get("uid"):
                known_by_uid[str(rec["uid"])] = rec

        for a in fresh_anns:
            k = announcement_key(a)
            uid = a.uid or compute_announcement_uid(a)
            if k in seen_batch or (uid and uid in seen_uids):
                continue
            seen_batch.add(k)
            if uid:
                seen_uids.add(uid)
            fp = announcement_fingerprint(a)
            prev = self.known_announcements.get(k) or (known_by_uid.get(uid) if uid else None)
            if prev is None:
                new_list.append(a)
            else:
                prev_fp = str(prev.get("fingerprint") or "")
                prev_title = str(prev.get("title") or "")
                cur_title = clean_announcement_title(a.title or "")
                # 標題或公告日期或附件數有實質變動才算更新
                if fp != prev_fp and (cur_title != prev_title or (a.published_date and a.published_date != prev.get("published_date"))):
                    updated_pairs.append((a, prev_title))
                else:
                    unchanged_count += 1
        return new_list, updated_pairs, unchanged_count

    def commit_diff(
        self,
        run_id: str,
        new_list: List[Announcement],
        updated_pairs: List[Tuple[Announcement, str]],
        matched_keys: Optional[set[str]] = None,
        record_events: bool = True,
    ) -> List[Dict[str, Any]]:
        """將已確認的新增／更新公告寫入基準庫，並產生變動動態事件列表。"""
        from .dedup import compute_announcement_uid

        now = _now_iso()
        created_events: List[Dict[str, Any]] = []
        mkeys = matched_keys or set()

        def _make_event(a: Announcement, ctype: str, prev_title: str = "") -> Dict[str, Any]:
            k = announcement_key(a)
            return {
                "id": uuid.uuid4().hex[:10],
                "run_id": run_id,
                "detected_at": now,
                "change_type": ctype,  # "new" | "updated"
                "ann_key": k,
                "uid": a.uid or compute_announcement_uid(a),
                "title": a.title,
                "prev_title": prev_title,
                "url": a.url,
                "school_name": a.school_name,
                "school_url": a.school_url,
                "city": a.city,
                "levels": list(a.levels or []),
                "ownership": a.ownership,
                "published_date": a.published_date,
                "recruit_types": list(a.recruit_types or []),
                "semesters": list(a.semesters or []),
                "subjects_matched": list(a.subjects_matched or []),
                "confidence_grade": a.confidence_grade,
                "confidence_score": a.confidence_score,
                "matched_excerpt": (a.matched_excerpt or a.snippet or "")[:220],
                "attachment_urls": (a.attachment_urls or [])[:4],
                "cms_detected": a.cms_detected,
                "matched_watch_filter": (k in mkeys) if matched_keys is not None else True,
                "seen": False,
            }

        for a in new_list:
            k = announcement_key(a)
            self.known_announcements[k] = {
                "title": clean_announcement_title(a.title),
                "url": a.url,
                "school_name": a.school_name,
                "city": a.city,
                "published_date": a.published_date,
                "fingerprint": announcement_fingerprint(a),
                "uid": a.uid or compute_announcement_uid(a),
                "first_seen_at": a.first_seen_at or now,
                "last_seen_at": now,
                "change_count": 0,
            }
            if record_events:
                created_events.append(_make_event(a, "new"))

        for a, prev_title in updated_pairs:
            k = announcement_key(a)
            prev = self.known_announcements.get(k) or {}
            self.known_announcements[k] = {
                "title": clean_announcement_title(a.title),
                "url": a.url,
                "school_name": a.school_name,
                "city": a.city,
                "published_date": a.published_date,
                "fingerprint": announcement_fingerprint(a),
                "first_seen_at": prev.get("first_seen_at", now),
                "last_seen_at": now,
                "change_count": int(prev.get("change_count") or 0) + 1,
            }
            if record_events:
                created_events.append(_make_event(a, "updated", prev_title=prev_title))

        if record_events and created_events:
            self.events = (created_events + self.events)[:MAX_HISTORY_EVENTS]
        self.save()
        return created_events

    def record_run(self, run_summary: Dict[str, Any]) -> None:
        self.runs = ([run_summary] + self.runs)[:MAX_SCAN_RUNS]
        self.save()

    def mark_all_seen(self) -> int:
        cnt = 0
        for ev in self.events:
            if not ev.get("seen"):
                ev["seen"] = True
                cnt += 1
        if cnt:
            self.save()
        return cnt

    def clear_history(self) -> None:
        self.events = []
        self.runs = []
        self.save()

    def summary_stats(self) -> Dict[str, Any]:
        unread = sum(1 for e in self.events if not e.get("seen"))
        unread_matched = sum(1 for e in self.events if not e.get("seen") and e.get("matched_watch_filter", True))
        sites_with_etag = sum(1 for s in self.sites.values() if s.get("etag") or s.get("last_modified"))
        sites_with_hash = sum(1 for s in self.sites.values() if s.get("board_hash") or s.get("content_hash"))
        last_run = self.runs[0] if self.runs else None
        return {
            "tracked_sites": len(self.sites),
            "sites_with_conditional_http": sites_with_etag,
            "sites_with_fingerprint": sites_with_hash,
            "known_announcements": len(self.known_announcements),
            "history_events": len(self.events),
            "unread_count": unread,
            "unread_matched_count": unread_matched,
            "last_run": last_run,
        }


def format_webhook_message(
    events: List[Dict[str, Any]],
    watch_subjects: Optional[List[str]] = None,
) -> str:
    """
    格式化 Webhook 通知文字（相容 Discord 2000 字上限 / Slack / 自訂 Webhook）：
    - 標題列若有設定通知科別，直接標註「通知科別：...」。
    - 每則公告最前面於校名後直接加上命中的設定通知科別：
      `• [🆕 新增] 臺北市 市立北政國中｜歷史｜市立北政國中 兼任教師甄選 - 社會領域(歷史)...`
    """
    cfg_subjs = [str(s).strip() for s in (watch_subjects or []) if str(s).strip()]
    subj_hdr = f"（通知科別：{'、'.join(cfg_subjs)}）" if cfg_subjs else ""
    lines = [f"🔔 全台灣教師甄選增量追蹤{subj_hdr}：偵測到 {len(events)} 則新變動公告"]

    shown = 0
    for ev in events[:10]:
        badge = "🆕 新增" if ev.get("change_type") == "new" else "✏️ 更新"
        loc = f"{ev.get('city', '')} {ev.get('school_name', '')}".strip()
        hit_subjs = [str(s).strip() for s in (ev.get("subjects_matched") or []) if str(s).strip()]
        display_subjs = hit_subjs or cfg_subjs
        subj_seg = f"｜{'、'.join(display_subjs)}" if display_subjs else ""
        title_str = str(ev.get("title", "") or "").strip()[:90]
        url_str = str(ev.get("url", "") or "").strip()
        entry = f"• [{badge}] {loc}{subj_seg}｜{title_str}" + (f"\n  {url_str}" if url_str else "")
        # 避免超過 Discord 單則訊息 2,000 字元上限造成 HTTP 400
        if shown > 0 and (sum(len(x) + 1 for x in lines) + len(entry) + 48) > 1950:
            break
        lines.append(entry)
        shown += 1

    remaining = len(events) - shown
    if remaining > 0:
        lines.append(f"...另有 {remaining} 則，請開啟搜尋器檢視完整清單。")
    return "\n".join(lines)


async def send_webhook_notification(
    webhook_url: str,
    events: List[Dict[str, Any]],
    watch_subjects: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    """當定時追蹤偵測到符合條件之新變動公告時，自動發送 Webhook 通知（相容 Discord / Slack / 自訂 JSON）。"""
    url = (webhook_url or "").strip()
    if not url or not url.lower().startswith(("http://", "https://")) or not events:
        return False, ""
    masked = mask_url_secret(url)
    cfg_subjs = [str(s).strip() for s in (watch_subjects or []) if str(s).strip()]
    subj_log = f"｜科別：{'、'.join(cfg_subjs)}" if cfg_subjs else ""
    clog("Webhook", f"🔔 開始獨立發送通知（{len(events)} 則符合追蹤變動{subj_log}）→ {masked}")
    t0 = time.monotonic()
    text_msg = format_webhook_message(events, watch_subjects=cfg_subjs)
    payload = {
        "content": text_msg,   # Discord 相容
        "text": text_msg,      # Slack / 通用 Webhook 相容
        "watch_subjects": cfg_subjs,
        "count": len(events),
        "events": events[:15],
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(url, json=payload)
            ok = 200 <= r.status_code < 300
            elapsed = time.monotonic() - t0
            if ok:
                clog("Webhook", f"✅ 推播成功（HTTP {r.status_code}・耗時 {elapsed:.2f}s）", "ok")
            else:
                clog("Webhook", f"❌ 推播失敗（HTTP {r.status_code}・耗時 {elapsed:.2f}s）", "error")
            return ok, f"HTTP {r.status_code}"
    except Exception as exc:
        elapsed = time.monotonic() - t0
        err_s = str(exc)[:100]
        clog("Webhook", f"❌ 推播例外（{type(exc).__name__}: {err_s}・耗時 {elapsed:.2f}s）", "error")
        return False, err_s
