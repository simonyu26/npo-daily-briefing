"""Manual, read-only probe of the CDJ link chain (no publication or payload logs)."""
import http.client
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

HOST = "cdj.sfaa.gov.tw"
START = f"https://{HOST}/Journal/Search"
PATHS = {
    "list": ("/Journal/Search", None),
    "period": ("/Journal/Period", "gno"),
    "article": ("/Journal/Content", "gno"),
    "pdf": ("/Journal/FileLoad", "no"),
}
LABELS = {"list": "各期列表", "period": "期別頁", "article": "單篇頁", "pdf": "PDF"}
MAX_HTML = 2 * 1024 * 1024
TIMEOUT = 30
MIN_INTERVAL = 1
MAX_REDIRECTS = 5
MAX_ARTICLES = 3


def allowed_url(url, stage):
    try:
        u = urllib.parse.urlsplit(url)
        path, key = PATHS[stage]
        if u.scheme != "https" or u.netloc.lower() != HOST or u.path != path or u.fragment:
            return False
        if key is None:
            return not u.query
        query = urllib.parse.parse_qsl(u.query, keep_blank_values=True, strict_parsing=True)
        return len(query) == 1 and query[0][0] == key and bool(
            re.fullmatch(r"[0-9]+", query[0][1])
        )
    except (ValueError, TypeError):
        return False


class Links(HTMLParser):
    def __init__(self, base, stage):
        super().__init__(convert_charrefs=True)
        self.base, self.stage = base, stage
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href")
        if not href:
            return
        try:
            url = urllib.parse.urljoin(self.base, href)
        except ValueError:
            return
        if allowed_url(url, self.stage) and url not in self.links:
            self.links.append(url)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Probe:
    def __init__(self, opener=None, clock=time.monotonic, sleep=time.sleep, log=print):
        self.opener = opener or urllib.request.build_opener(NoRedirect()).open
        self.clock, self.sleep, self.log = clock, sleep, log
        self.last_request = None

    def _wait(self):
        if self.last_request is not None:
            remaining = MIN_INTERVAL - (self.clock() - self.last_request)
            if remaining > 0:
                self.sleep(remaining)
        self.last_request = self.clock()

    def _emit(self, stage, status, start, count):
        code = status if isinstance(status, int) else "無回應"
        self.log(f"{LABELS[stage]}：HTTP {code}；耗時 {self.clock() - start:.2f} 秒；筆數 {count}")

    def _request(self, stage, url, next_stage=None):
        """One attempt, explicitly following only allowed same-stage redirects."""
        for _ in range(MAX_REDIRECTS + 1):
            if not allowed_url(url, stage):
                return None
            self._wait()
            start = self.clock()
            status = None
            count = 0
            try:
                headers = {"User-Agent": "NPO-Daily-Briefing CDJ connectivity check"}
                if stage == "pdf":
                    headers["Range"] = "bytes=0-4"
                req = urllib.request.Request(url, headers=headers)
                try:
                    response = self.opener(req, timeout=TIMEOUT)
                except urllib.error.HTTPError as exc:
                    response = exc
                with response as resp:
                    status = resp.getcode()
                    if status in (301, 302, 303, 307, 308):
                        location = resp.headers.get("Location")
                        try:
                            redirect = urllib.parse.urljoin(url, location) if location else ""
                        except ValueError:
                            redirect = ""
                        if not allowed_url(redirect, stage):
                            return None
                        url = redirect
                        continue
                    if stage == "pdf":
                        if status in (200, 206) and resp.read(5) == b"%PDF-":
                            count = 1
                            return True
                        return None
                    if status != 200:
                        return None
                    payload = resp.read(MAX_HTML + 1)
                    if len(payload) > MAX_HTML:
                        return None
                    charset = resp.headers.get_content_charset() or "utf-8"
                    parser = Links(url, next_stage)
                    parser.feed(payload.decode(charset, errors="replace"))
                    parser.close()
                    count = len(parser.links)
                    # An editorial may be a valid article but have no PDF.
                    if not count and stage != "article":
                        return None
                    return parser.links
            except (TimeoutError, OSError, http.client.HTTPException, ValueError, LookupError):
                return None
            finally:
                self._emit(stage, status, start, count)
        return None

    def get(self, stage, url, next_stage=None):
        for _ in range(2):
            value = self._request(stage, url, next_stage)
            if value is not None:
                return value
        return None

    def run(self):
        periods = self.get("list", START, "period")
        if periods:
            # The source assigns increasing gno values to newer periods.
            latest = max(periods, key=lambda u: int(urllib.parse.parse_qs(
                urllib.parse.urlsplit(u).query)["gno"][0]))
            articles = self.get("period", latest, "article")
            if articles:
                for article in articles[:MAX_ARTICLES]:
                    pdfs = self.get("article", article, "pdf")
                    if pdfs is None:
                        break
                    if not pdfs:
                        continue
                    if self.get("pdf", pdfs[0]):
                        self.log("連線實測成功")
                        return True
                    break
        self.log("本次不可驗證")
        return False


def main():
    return 0 if Probe().run() else 1


if __name__ == "__main__":
    raise SystemExit(main())
