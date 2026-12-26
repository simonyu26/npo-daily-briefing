import io
from email.message import Message
from pathlib import Path
from urllib.error import URLError

from scripts.check_cdj_connectivity import Probe, START, HOST, allowed_url

FIXTURES = Path(__file__).parent / "fixtures" / "cdj"


class Response(io.BytesIO):
    def __init__(self, status, content=b"", location=None):
        super().__init__(content)
        self.status = status
        self.headers = Message()
        if location:
            self.headers["Location"] = location
        self.read_sizes = []

    def getcode(self):
        return self.status

    def read(self, size=-1):
        self.read_sizes.append(size)
        return super().read(size)


def html(name, status=200):
    return Response(status, (FIXTURES / name).read_bytes())


def fake_probe(responses):
    now = [0.0]
    requests, logs = [], []

    def sleep(seconds):
        now[0] += seconds

    def open_response(req, timeout):
        requests.append((req.full_url, now[0], timeout, req.get_header("Range")))
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    return Probe(open_response, lambda: now[0], sleep, logs.append), requests, logs


def test_success_and_range_ignored():
    pdf = Response(200, b"%PDF-fake not read")
    probe, requests, logs = fake_probe([html("list.html"), html("period.html"), html("article.html"), pdf])
    assert probe.run()
    assert len(requests) == 4
    assert [r[1] for r in requests] == [0, 1, 2, 3]
    assert all(r[2] == 30 for r in requests)
    assert requests[-1][-1] == "bytes=0-4"
    assert pdf.closed and pdf.read_sizes == [5]
    assert logs[-1] == "連線實測成功"
    assert "筆數 2" in logs[0] and "筆數 4" in logs[1]
    assert all("https://" not in line and "假" not in line for line in logs)


def test_retry_failure_stops_and_redacts():
    probe, reqs, logs = fake_probe([URLError("private-url"), Response(502)])
    assert not probe.run()
    assert len(reqs) == 2 and reqs[1][1] - reqs[0][1] >= 1
    assert "無回應" in logs[0] and "HTTP 502" in logs[1]
    assert all("private-url" not in x for x in logs)
    assert logs[-1] == "本次不可驗證"


def test_parse_error_on_200_retries():
    probe, reqs, logs = fake_probe([html("editorial.html"), html("list.html"), Response(502), Response(502)])
    assert not probe.run()
    assert reqs[0][0] == reqs[1][0] == START
    assert len(reqs) == 4 and "筆數 0" in logs[0]


def test_editorial_then_third_article_succeeds():
    pdf = Response(206, b"%PDF-")
    probe, reqs, logs = fake_probe([html("list.html"), html("period.html"), html("editorial.html"), html("editorial.html"), html("article.html"), pdf])
    assert probe.run()
    assert reqs[4][0].endswith("gno=25")
    assert len(reqs) == 6


def test_only_three_articles_and_invalid_pdf():
    probe, reqs, _ = fake_probe([html("list.html"), html("period.html")] + [html("editorial.html") for _ in range(3)])
    assert not probe.run() and len(reqs) == 5
    probe, reqs, _ = fake_probe([html("list.html"), html("period.html"), html("article.html"), Response(200, b"<html>"), Response(206, b"<html>")])
    assert not probe.run() and len(reqs) == 5


def test_redirect_safety_and_delay():
    valid = f"https://{HOST}/Journal/Search"
    probe, reqs, _ = fake_probe([Response(302, location=valid), html("list.html"), Response(302, location="https://example.invalid/Journal/Period?gno=123"), Response(302, location="http://" + HOST + "/Journal/Period?gno=123")])
    assert not probe.run()
    assert [r[1] for r in reqs] == [0, 1, 2, 3]
    assert all(HOST in r[0] for r in reqs)
    assert not allowed_url(f"https://{HOST}@example.invalid/Journal/Search", "list")
    assert not allowed_url(f"https://{HOST}/Journal/Content?gno=1&extra=2", "article")
