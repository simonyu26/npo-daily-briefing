"""從本地季刊檔挑選每日選讀；不連網、不呼叫模型。"""
import re
from collections import Counter
from pathlib import Path

from scripts import collect_cdj as cdj

FIELDS = ("code", "titleZh", "authors", "issueNumber", "url", "pdfUrl",
          "pubDate", "issuePubDate", "abstractExcerpt")
KIND = "cdj-reading"
CODE = re.compile(r"CDJ-[1-9][0-9]{0,3}-[1-9][0-9]{0,2}")


def excerpt(text):
    if len(text) <= 200:
        return text
    head = text[:200]
    end = max(head.rfind(c) for c in "。？?；;")
    if end >= 99:
        return head[:end + 1]
    comma = max(head.rfind(c) for c in "，,")
    return (head[:comma + 1] if comma >= 0 else head) + "……"


def candidates(root):
    root = Path(root)
    config = cdj.load_config(root / "config" / "cdj_exclusions.json")
    _, _, files = cdj.load_store(root / "data" / "journals" / "cdj")
    result = {}
    for n, issue in files.items():
        if n in config.issues:
            continue
        issue_date = cdj.iso_date(issue["pubDate"])
        for item in issue["articles"]:
            if (item.get("bibliographyOnly") is True or item.get("isEditorial") is True
                    or cdj.bibliography_only(n, cdj.article_id(item), config)
                    or cdj.excluded(n, cdj.article_id(item), config)):
                continue
            if not isinstance(item["abstractZh"], str):
                raise ValueError("摘要格式不符")
            if not item["abstractZh"].strip():
                continue
            if (not CODE.fullmatch(item["code"]) or item["code"] in result
                    or int(item["code"].split("-")[1]) != n
                    or not isinstance(item["order"], int) or item["order"] < 1
                    or any(type(item[field]) is not str for field in
                           ("titleZh", "authors", "url", "pdfUrl", "pubDate"))
                    or not item["titleZh"].strip()):
                raise ValueError("選讀欄位不符")
            if item["pubDate"]:
                cdj.iso_date(item["pubDate"])
            record = {k: item[k] for k in ("code", "titleZh", "authors", "url", "pdfUrl", "pubDate")}
            record.update(issueNumber=n, issuePubDate=issue_date,
                          abstractExcerpt=excerpt(item["abstractZh"]))
            result[item["code"]] = (item["order"], record)
    return result


def select_reading(root, history, today):
    try:
        pool = candidates(root)
        counts = Counter(r["code"] for r in history if r.get("kind") == KIND
                         and r.get("date_reported", "") < today)
        ordered = sorted(pool, key=lambda code: (counts[code], -pool[code][1]["issueNumber"],
                                                  pool[code][0], code))
        selected = [pool[code][1] for code in ordered[:2]]
    except Exception:
        # 可選區塊失敗不阻擋晨報；不輸出來源內容或例外文字。
        print("季刊選讀：可用 0 篇，選取 0 篇（資料讀取失敗）", flush=True)
        return []
    issues = "、".join(str(n) for n in dict.fromkeys(r["issueNumber"] for r in selected))
    print(f"季刊選讀：可用 {len(pool)} 篇，選取 {len(selected)} 篇" +
          (f"，期數 {issues}" if issues else ""), flush=True)
    return selected


def validate_reading(reading, root):
    if not isinstance(reading, list) or len(reading) > 2:
        raise ValueError("季刊選讀篇數或格式不符")
    if not reading:
        return
    try:
        pool = candidates(root)
        seen = set()
        for item in reading:
            code = item["code"]
            if code in seen or item != pool[code][1]:
                raise ValueError
            seen.add(code)
    except Exception:
        raise ValueError("季刊選讀與本地來源不符") from None


def history_entries(reading, today):
    return [{"date_reported": today, "code": item["code"], "kind": KIND} for item in reading]
