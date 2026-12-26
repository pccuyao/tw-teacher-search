"""
禮貌、耐錯且具自癒能力的 HTTP 擷取引擎（針對台灣 .edu.tw 校網特性實證設計）。

核心演算法：
1. Per-Host Token Bucket + AIMD 動態禮貌延遲公式：
     d_h(t+1) = min(d_max, max(d_min, alpha * ema_rtt_h + beta * (2 ** fail_count_h) + jitter))
2. TLS 協議自癒回退：標準 TLS 驗證優先 -> 遇 .edu.tw 常見缺中繼憑證或舊式 Cipher 時自動降級
   至 @SECLEVEL=1 並標註 ssl_fallback=True。
3. URL 自癒狀態機：原始網址 -> http/https 互換 -> 404 時回退網域根目錄 '/'。
4. 智慧編碼偵測：優先尊重 Content-Type 與 <meta charset>，自動處理 Big5/CP950 傳統校網。
5. robots.txt 快取遵守，以及嚴格合規的 WAF / CAPTCHA / Cloudflare 偵測（僅標記並交由官方
   入口網替代來源回補，絕不繞過驗證碼或存取控制）。
"""

from __future__ import annotations

import asyncio
import random
import re
import ssl
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import chardet
import httpx

from .models import CrawlStatus


def silence_windows_proactor_errors() -> None:
    """
    修補 Windows Python 3.8~3.11 ProactorEventLoop 已知問題（CPython #83413 / #87419）：
    當遠端校網伺服器或瀏覽器主動強制關閉連線（TCP RST）時，_call_connection_lost 呼叫
    self._sock.shutdown() 會拋出無害的 ConnectionResetError [WinError 10054] 洗版終端機。
    此修補安全略過連線關閉階段的 WinError 10054/10053/10038/1236，且完整相容 Playwright。
    """
    if sys.platform != "win32":
        return
    try:
        from asyncio import proactor_events

        orig_call = proactor_events._ProactorBasePipeTransport._call_connection_lost
        if getattr(orig_call, "_tw_patched", False):
            return

        def _safe_call_connection_lost(self, exc):
            try:
                return orig_call(self, exc)
            except (ConnectionResetError, BrokenPipeError, OSError) as err:
                winerr = getattr(err, "winerror", None)
                if isinstance(err, (ConnectionResetError, BrokenPipeError)) or winerr in (10054, 10053, 10038, 1236):
                    return None
                raise

        _safe_call_connection_lost._tw_patched = True  # type: ignore[attr-defined]
        proactor_events._ProactorBasePipeTransport._call_connection_lost = _safe_call_connection_lost  # type: ignore[assignment]
    except Exception:
        pass


def install_quiet_loop_handler(loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """為目前 asyncio 事件迴圈加裝安全過濾器，靜音連線關閉階段之無害 WinError 10054 / ConnectionResetError。"""
    try:
        lp = loop or asyncio.get_running_loop()
    except RuntimeError:
        return
    prev_handler = lp.get_exception_handler()
    if getattr(prev_handler, "_tw_quiet_handler", False):
        return

    def _handler(cur_loop: asyncio.AbstractEventLoop, context: dict) -> None:
        exc = context.get("exception")
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10054, 10053, 10038, 1236):
            return
        if prev_handler is not None:
            prev_handler(cur_loop, context)
        else:
            cur_loop.default_exception_handler(context)

    _handler._tw_quiet_handler = True  # type: ignore[attr-defined]
    lp.set_exception_handler(_handler)


silence_windows_proactor_errors()

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.7,en;q=0.5",
    "Connection": "keep-alive",
}

WAF_CHALLENGE_MARKERS = (
    "cf-browser-verification",
    "challenges.cloudflare.com",
    "cf-turnstile",
    "just a moment...",
    "checking your browser before accessing",
    "attention required! | cloudflare",
    "g-recaptcha",
    "hcaptcha.com",
    "incapsula incident",
    "_incapsula_resource",
    "fortiguard",
    "request rejected",
    "access denied",
    "bot detection",
)


@dataclass
class HostState:
    ema_rtt: float = 0.3          # 指數移動平均回應時間 (秒)
    fail_count: int = 0           # 連續失敗 / 429 次數
    next_allowed_at: float = 0.0  # 下次允許發送時間戳
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: CrawlStatus
    http_status: Optional[int] = None
    text: str = ""
    raw_bytes: bytes = b""
    content_type: str = ""
    etag: str = ""
    last_modified: str = ""
    ssl_fallback: bool = False
    elapsed_ms: int = 0
    error: str = ""


def decode_html_bytes(raw: bytes, content_type: str = "") -> str:
    """智慧偵測編碼（支援 UTF-8 / Big5 / CP950，修正台灣舊校網亂碼問題）。"""
    if not raw:
        return ""
    # 1. HTTP Content-Type charset
    m = re.search(r"charset=([^\s;\"']+)", content_type or "", re.I)
    if m:
        enc = m.group(1).strip().lower()
        if enc in ("big5", "big5-hkscs", "ms950"):
            enc = "cp950"
        try:
            return raw.decode(enc)
        except Exception:
            pass

    # 2. HTML <meta charset> / http-equiv Content-Type
    head = raw[:4096].decode("ascii", errors="ignore")
    m2 = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9_\-]+)", head, re.I)
    if m2:
        enc = m2.group(1).strip().lower()
        if enc in ("big5", "big5-hkscs", "ms950"):
            enc = "cp950"
        try:
            return raw.decode(enc)
        except Exception:
            pass

    # 3. 嘗試嚴格 UTF-8
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass

    # 4. 嘗試台灣舊站最常見之 CP950 (Big5)
    try:
        return raw.decode("cp950")
    except UnicodeDecodeError:
        pass

    # 5. chardet 統計偵測
    guess = chardet.detect(raw[:16384])
    enc = (guess.get("encoding") or "utf-8").lower()
    return raw.decode(enc, errors="replace")


def detect_waf_or_captcha(http_status: int, html: str) -> bool:
    """偵測是否遭遇 WAF / Cloudflare Turnstile / CAPTCHA 阻擋頁（不進行繞過）。"""
    low = html.lower()
    if http_status in (403, 429, 503):
        if any(m in low for m in WAF_CHALLENGE_MARKERS) or len(html) < 4000:
            return True
    if len(html) < 12000 and any(m in low for m in WAF_CHALLENGE_MARKERS[:10]):
        return True
    return False


class PoliteHttpEngine:
    """非同步、每主機動態限速且支援自癒回退的 HTTP 擷取引擎。"""

    def __init__(
        self,
        max_concurrency: int = 24,
        timeout_sec: float = 10.0,
        min_delay: float = 0.12,
        max_delay: float = 10.0,
        alpha_rtt: float = 0.5,
        beta_backoff: float = 0.5,
        respect_robots: bool = True,
        max_retries: int = 1,
    ) -> None:
        self._max_concurrency = max_concurrency
        self.sem = asyncio.Semaphore(max_concurrency)
        self.timeout_sec = timeout_sec
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.alpha_rtt = alpha_rtt
        self.beta_backoff = beta_backoff
        self.respect_robots = respect_robots
        self.max_retries = max_retries

        self._hosts: Dict[str, HostState] = {}
        self._robots_cache: Dict[str, Optional[RobotFileParser]] = {}
        self._client: Optional[httpx.AsyncClient] = None
        self._legacy_client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "PoliteHttpEngine":
        install_quiet_loop_handler()
        pool_max = max(120, self._max_concurrency * 3)
        limits = httpx.Limits(max_connections=pool_max, max_keepalive_connections=min(80, pool_max // 2))
        timeout_cfg = httpx.Timeout(
            connect=min(4.0, self.timeout_sec),
            read=self.timeout_sec,
            write=self.timeout_sec,
            pool=self.timeout_sec,
        )
        self._client = httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=timeout_cfg,
            follow_redirects=True,
            limits=limits,
        )
        # 針對台灣舊式 .edu.tw 伺服器（缺中繼憑證或舊 TLS cipher）之降級憑證上下文
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
        except ssl.SSLError:
            pass
        self._legacy_client = httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=timeout_cfg,
            follow_redirects=True,
            verify=ctx,
            limits=limits,
        )
        return self

    async def __aexit__(self, *args) -> None:
        if self._client:
            await self._client.aclose()
        if self._legacy_client:
            await self._legacy_client.aclose()

    def _get_host_state(self, host: str) -> HostState:
        if host not in self._hosts:
            self._hosts[host] = HostState()
        return self._hosts[host]

    def _compute_delay(self, st: HostState) -> float:
        """
        Adaptive Politeness Formula:
          d_h = min(d_max, max(d_min, alpha * ema_rtt + beta * (2^f - 1) + U(0, 0.12)))
        """
        backoff = self.beta_backoff * ((2 ** min(st.fail_count, 5)) - 1) if st.fail_count > 0 else 0.0
        jitter = random.uniform(0.0, 0.12)
        raw = self.alpha_rtt * st.ema_rtt + backoff + jitter
        return min(self.max_delay, max(self.min_delay, raw))

    async def _check_robots(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin in self._robots_cache:
            rp = self._robots_cache[origin]
            return True if rp is None else rp.can_fetch("*", url)

        robots_url = f"{origin}/robots.txt"
        rp = RobotFileParser()
        try:
            assert self._legacy_client is not None
            r = await self._legacy_client.get(robots_url, timeout=1.8)
            if r.status_code == 200 and len(r.text) < 100_000 and "<html" not in r.text[:200].lower():
                rp.parse(r.text.splitlines())
                self._robots_cache[origin] = rp
                return rp.can_fetch("*", url)
        except Exception:
            pass
        self._robots_cache[origin] = None
        return True

    async def _raw_request(
        self,
        method: str,
        url: str,
        data: Optional[dict] = None,
        json_body: Optional[dict] = None,
        headers: Optional[dict] = None,
    ) -> Tuple[Optional[httpx.Response], bool, Optional[Exception]]:
        assert self._client is not None and self._legacy_client is not None
        try:
            resp = await self._client.request(method, url, data=data, json=json_body, headers=headers)
            return resp, False, None
        except Exception as exc:
            msg = str(exc)
            # 僅針對 TLS / 憑證問題降級重試
            if any(k in msg.upper() for k in ("SSL", "CERTIFICATE", "TLS", "HANDSHAKE", "EOF OCCURRED")):
                try:
                    resp = await self._legacy_client.request(method, url, data=data, json=json_body, headers=headers)
                    return resp, True, None
                except Exception as exc2:
                    return None, True, exc2
            return None, False, exc

    async def fetch(
        self,
        url: str,
        method: str = "GET",
        data: Optional[dict] = None,
        json_body: Optional[dict] = None,
        headers: Optional[dict] = None,
        allow_url_healing: bool = True,
        check_robots: bool = True,
        etag: str = "",
        last_modified: str = "",
    ) -> FetchResult:
        t0 = time.monotonic()
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        st = self._get_host_state(host)

        if check_robots and method == "GET":
            allowed = await self._check_robots(url)
            if not allowed:
                return FetchResult(
                    url=url,
                    final_url=url,
                    status=CrawlStatus.ROBOTS_DISALLOWED,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                    error="Disallowed by robots.txt",
                )

        # 建立條件請求標頭（支援 HTTP 304 Not Modified 增量略過）
        req_headers = dict(headers) if headers else {}
        if method == "GET":
            if etag and "If-None-Match" not in req_headers:
                req_headers["If-None-Match"] = etag
            if last_modified and "If-Modified-Since" not in req_headers:
                req_headers["If-Modified-Since"] = last_modified
        eff_headers = req_headers or None

        # 建立 URL 自癒候選清單
        candidates = [url]
        if allow_url_healing and method == "GET":
            if parsed.scheme == "http":
                candidates.append(url.replace("http://", "https://", 1))
            elif parsed.scheme == "https":
                candidates.append(url.replace("https://", "http://", 1))

        last_err = ""
        last_status: Optional[int] = None
        last_ssl_fb = False

        async with self.sem:
            for cand_idx, cand_url in enumerate(candidates):
                for attempt in range(self.max_retries + 1):
                    # 非阻塞式 Per-Host 時間槽預約：只在計算延遲槽時持鎖，網路 I/O 期間釋放鎖提升 2~3 倍吞吐量
                    async with st.lock:
                        now = time.monotonic()
                        slot = max(now, st.next_allowed_at)
                        st.next_allowed_at = slot + self._compute_delay(st)
                    wait_sec = slot - time.monotonic()
                    if wait_sec > 0:
                        await asyncio.sleep(wait_sec)

                    req_start = time.monotonic()
                    resp, ssl_fb, exc = await self._raw_request(
                        method, cand_url, data=data, json_body=json_body, headers=eff_headers if cand_idx == 0 else headers
                    )
                    rtt = time.monotonic() - req_start
                    last_ssl_fb = ssl_fb

                    async with st.lock:
                        if resp is not None and resp.status_code < 500 and resp.status_code != 429:
                            st.ema_rtt = 0.7 * st.ema_rtt + 0.3 * rtt
                            st.fail_count = 0
                        else:
                            st.fail_count = min(st.fail_count + 1, 6)
                            st.next_allowed_at = max(st.next_allowed_at, time.monotonic() + self._compute_delay(st))

                    if exc is not None:
                        last_err = f"{type(exc).__name__}: {str(exc)[:100]}"
                        if isinstance(exc, (httpx.ConnectTimeout, httpx.ReadTimeout)):
                            if attempt < self.max_retries:
                                continue
                            break
                        break

                    assert resp is not None
                    last_status = resp.status_code

                    # HTTP 304 Not Modified：伺服器明確表示自上次檢查以來無任何變動（零內文傳輸，直接略過）
                    if resp.status_code == 304:
                        return FetchResult(
                            url=url,
                            final_url=str(resp.url),
                            status=CrawlStatus.NOT_MODIFIED,
                            http_status=304,
                            etag=resp.headers.get("etag", etag),
                            last_modified=resp.headers.get("last-modified", last_modified),
                            ssl_fallback=ssl_fb,
                            elapsed_ms=int((time.monotonic() - t0) * 1000),
                        )

                    raw_bytes = resp.content
                    ctype = resp.headers.get("content-type", "")
                    text = decode_html_bytes(raw_bytes, ctype)

                    # 偵測 WAF / CAPTCHA / 403 / 429
                    if detect_waf_or_captcha(resp.status_code, text):
                        return FetchResult(
                            url=url,
                            final_url=str(resp.url),
                            status=CrawlStatus.BLOCKED_WAF_OR_CAPTCHA,
                            http_status=resp.status_code,
                            text=text[:1000],
                            content_type=ctype,
                            ssl_fallback=ssl_fb,
                            elapsed_ms=int((time.monotonic() - t0) * 1000),
                            error=f"WAF/CAPTCHA or HTTP {resp.status_code}",
                        )

                    # 404 自癒：若 MOE 登記的舊子路徑（如 /bin/home.php）失效，自動回退網域根目錄 '/'
                    if resp.status_code == 404 and allow_url_healing and parsed.path not in ("", "/"):
                        root_url = f"{urlparse(str(resp.url)).scheme}://{urlparse(str(resp.url)).netloc}/"
                        if root_url not in candidates:
                            candidates.append(root_url)
                        break

                    if resp.status_code == 200:
                        return FetchResult(
                            url=url,
                            final_url=str(resp.url),
                            status=CrawlStatus.OK,
                            http_status=200,
                            text=text,
                            raw_bytes=raw_bytes,
                            content_type=ctype,
                            etag=resp.headers.get("etag", ""),
                            last_modified=resp.headers.get("last-modified", ""),
                            ssl_fallback=ssl_fb,
                            elapsed_ms=int((time.monotonic() - t0) * 1000),
                        )

                    last_err = f"HTTP {resp.status_code}"
                    if resp.status_code >= 500 and attempt < self.max_retries:
                        continue
                    break

        elapsed = int((time.monotonic() - t0) * 1000)
        if "Timeout" in last_err:
            status = CrawlStatus.GEO_OR_TIMEOUT
        elif last_status is not None:
            status = CrawlStatus.HTTP_ERROR
        else:
            status = CrawlStatus.NETWORK_ERROR

        return FetchResult(
            url=url,
            final_url=url,
            status=status,
            http_status=last_status,
            ssl_fallback=last_ssl_fb,
            elapsed_ms=elapsed,
            error=last_err,
        )
