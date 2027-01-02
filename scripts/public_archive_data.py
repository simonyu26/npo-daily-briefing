"""只公開晨報畫面本來就展示、典藏需要的資料；不帶抓取全文或未知模型欄位。"""
from scripts.cdj_reading import FIELDS as CDJ_FIELDS

ITEM_FIELDS = ('code', 'titleZh', 'titleOrig', 'shortTitle', 'authors', 'publisher', 'journal', 'pubDate',
               'year', 'doi', 'url', 'tags', 'concepts', 'action', 'tldr', 'critiques', 'consultant',
               'teachingQ', 'abstractZh', 'abstractOrig', 'abstractStatus', 'abstractLang', 'point', 'value', 'deep', 'relevance', 'summaryZh', 'group')


def archive_report(report):
    def item(value, main=False):
        fields = ITEM_FIELDS + (('region', 'focusLabel', 'backfillNote', 'sourceRegion', 'isBackfill') if main else ())
        result = {key: value[key] for key in fields if key in value}
        # Nested unknown fields must not sneak a source全文 into public data either.
        for key in ('tags', 'concepts', 'critiques'):
            if key in result:
                result[key] = [v for v in result[key] if isinstance(v, str)]
        result['bullets'] = [{k: b[k] for k in ('text', 'quote', 'quoteZh') if isinstance(b.get(k), str)} for b in value.get('bullets', []) if isinstance(b, dict)]
        result['refs'] = [item(ref) for ref in value.get('refs', [])]
        return {key: val for key, val in result.items() if key in ('bullets', 'refs', 'tags', 'concepts', 'critiques') or isinstance(val, (str, int, float, bool)) or val is None}
    result = {k: report[k] for k in ('date', 'title', 'weekday', 'topic', 'theme_en', 'shortfall') if k in report}
    result['articles'] = [item(article, main=True) for article in report['articles']]
    if 'cdjReading' in report:
        result['cdjReading'] = [{key: entry[key] for key in CDJ_FIELDS if key in entry}
                                for entry in report['cdjReading']]
    if 'papers' in report:
        result['papers'] = [item(paper) for paper in report['papers']]
    return result
