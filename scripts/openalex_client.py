"""OpenAlex 唯讀共用傳輸：無金鑰略過、單一節流及失敗退路，不外洩網址。"""
import json
from email.utils import parsedate_to_datetime
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def transport(url, headers, timeout):
    request = urllib.request.Request(url, headers=headers)
    try:
        response = urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, response.headers, response.read(4 * 1024 * 1024 + 1)


class OpenAlexClient:
    def __init__(self, clock=time.monotonic, sleep=time.sleep, jitter=lambda: random.uniform(0, .25), walltime=time.time):
        self.clock, self.sleep, self.jitter, self.walltime = clock, sleep, jitter, walltime
        self.next_at = 0
        self.disabled = False
        self.cache = {}
        self.key_logged = False

    def get(self, endpoint, *, headers=None, timeout=12, request=transport,
            budget=lambda seconds: seconds, log=lambda msg: None):
        key = os.environ.get("OPENALEX_API_KEY", "").strip()
        if not self.key_logged:
            log(f"OpenAlex 金鑰已設定：{int(bool(key))}")
            self.key_logged = True
        if not key or self.disabled:
            return None
        if endpoint in self.cache:
            return self.cache[endpoint]
        # Only the official HTTPS endpoint may receive the credential.
        if not endpoint.startswith("https://api.openalex.org/"):
            return None
        url = endpoint + ("&" if "?" in endpoint else "?") + urllib.parse.urlencode({"api_key": key})
        def unavailable():
            self.cache[endpoint] = None
            return None

        for attempt in range(2):
            try:
                delay = max(0, self.next_at - self.clock())
                if budget(timeout + delay) < timeout + delay:
                    if attempt:
                        self.disabled = True
                    return None
                if delay:
                    self.sleep(delay)
                started = self.clock()
                self.next_at = started + 0.75
                status, response_headers, raw = request(url, headers or {"Accept": "application/json"}, budget(timeout))
                log(f"OpenAlex HTTP {int(status)}，{self.clock()-started:.2f} 秒")
                if status == 200:
                    if len(raw) > 4 * 1024 * 1024:
                        return unavailable()
                    result = json.loads(raw)
                    if not isinstance(result, dict):
                        return unavailable()
                    self.cache[endpoint] = result
                    return result
                if status != 429:
                    return unavailable()
                # 日額耗盡、沒有明確短 Retry-After 或第二次 429，當次流程停用 OA。
                safe_headers = {str(k).casefold(): str(v) for k,v in response_headers.items()}
                retry = safe_headers.get("retry-after", "")
                detail = raw[:4096].lower()
                daily = (b"daily" in detail or b"quota" in detail or
                         safe_headers.get("x-ratelimit-remaining") == "0")
                try:
                    retry_seconds = int(retry) if retry.isdigit() else parsedate_to_datetime(retry).timestamp() - self.walltime()
                except (ValueError, TypeError, OverflowError):
                    retry_seconds = -1
                if attempt or daily or not 0 <= retry_seconds <= 15:
                    self.disabled = True
                    return unavailable()
                wait = max(1, retry_seconds) + min(.25, max(0, self.jitter()))
                if budget(timeout + wait) < timeout + wait:
                    self.disabled = True
                    return None
                self.next_at = max(self.next_at, self.clock() + wait)
            except Exception:
                if attempt:
                    self.disabled = True
                # 不輸出原始例外、URL、金鑰或回應。其他來源照常使用。
                log("OpenAlex 查詢略過")
                return unavailable()
        return None


client = OpenAlexClient()
