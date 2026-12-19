import datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from lib import juejin, normalize, pipeline, schema, web_search_keyless
from tests.test_juejin import _diagnose_sources


WINDOW = ("2024-01-01", "2024-01-31")
STAMP = 1704067200
VIDEO = "https://www.douyin.com/video/123"


def _retrieve(source, window=WINDOW):
    query = schema.SubQuery("primary", "cats", "cats", [source])
    return pipeline._retrieve_stream_impl(
        topic="cats", subquery=query, source=source, config={}, depth="default",
        date_range=window, runtime=None, mock=False,
    )


def test_opt_in_and_exclude():
    sources = {"weibo", "zhihu", "bilibili", "douyin"}
    names = ",".join(sorted(sources))
    assert not sources.intersection(_diagnose_sources([]))
    assert sources <= set(_diagnose_sources(["--search", names]))
    assert sources <= set(_diagnose_sources([], {"INCLUDE_SOURCES": names}))
    assert not sources.intersection(_diagnose_sources([], {"INCLUDE_SOURCES": names, "EXCLUDE_SOURCES": names}))


def test_douyin_historical_filter_and_fallback(monkeypatch):
    undated = {"title": "cats", "url": VIDEO}
    def first(query, *args, **kwargs):
        assert query == "site:douyin.com cats"
        return [undated, dict(undated, date="2023-12-31"),
                dict(undated, date="2024-02-01"), dict(undated, date="bad"),
                dict(undated, date=WINDOW[0], url="https://example.org/video/1")], web_search_keyless.OK

    def second(*args, **kwargs):
        return [dict(undated, id="WK1", date=WINDOW[1])], web_search_keyless.OK

    monkeypatch.setattr(web_search_keyless, "_ddg_rung", first)
    monkeypatch.setattr(web_search_keyless, "_startpage_rung", second)
    rows, _ = _retrieve("douyin")
    assert [(r["url"], r["date"]) for r in rows] == [(VIDEO, WINDOW[1])]


def test_douyin_undated_only_current(monkeypatch):
    def hits(*args, **kwargs):
        return [{"title": "cats", "url": VIDEO}], {}
    monkeypatch.setattr(web_search_keyless, "keyless_search", hits)
    assert not _retrieve("douyin")[0]
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    result, _ = _retrieve("douyin", (today, today))
    assert result[0]["url"] == VIDEO
    assert not result[0]["date"]


def test_weibo_nested_cards(monkeypatch):
    def get(method, url, **kwargs):
        assert parse_qs(urlsplit(url).query)["containerid"] == ["100103type=2&q=cats"]
        post = {"mid": "55", "text": "cats", "created_at": "Mon Jan 01 08:00:00 +0800 2024",
                "user": {"screen_name": "reader"}}
        return {"data": {"cards": [None, {"card_group": []}, {"card_group": None},
                                   {"card_group": [None, {}, {"mblog": post}, {"mblog": dict(post, mid="56", created_at=STAMP)}]},
                                   {"mblog": dict(post, mid="57", created_at=STAMP-1)}]}}
    monkeypatch.setattr(juejin.http, "request", get)
    rows, _ = _retrieve("weibo")
    assert [r["id"] for r in rows] == ["55", "56"]
    normalized = normalize.normalize_source_items("weibo", rows, *WINDOW)
    assert normalized[0].author == "reader"
    assert normalized[0].published_at == WINDOW[0]
    assert normalized[0].snippet == "cats"


def test_zhihu_partial(monkeypatch):
    def get(method, url, **kwargs):
        if "offset=20" in url:
            raise TimeoutError("timed out")
        answer = {"id": 1, "type": "answer", "question": {"id": 2, "title": "cats"},
                  "created_time": STAMP, "excerpt": "cats", "author": None}
        return {"data": [{"object": answer}, {"object": answer}, {"object": None}],
                "paging": {"is_end": False}}
    monkeypatch.setattr(juejin.http, "request", get)
    rows, artifact = _retrieve("zhihu")
    assert [r["url"] for r in rows] == ["https://www.zhihu.com/question/2/answer/1"]
    assert artifact["_source_outcome"]["state"] == schema.PARTIAL


def test_bilibili_comments(monkeypatch):
    def get(method, url, **kwargs):
        if "/search/" in url:
            video = {"bvid": "BV123", "aid": 42, "mid": 7, "pubdate": STAMP,
                     "title": "<em>cats</em>", "comment": 2}
            return {"code": 0, "data": {"result": [video]}}
        assert parse_qs(urlsplit(url).query)["oid"] == ["42"]
        return {"code": 0, "data": {"replies": [
            {"member": {"mid": 7}, "content": {"message": "self"}, "like": 10},
            {"member": {"mid": 8, "uname": "reader"}, "content": {"message": "hello"}, "like": 6},
        ]}}
    monkeypatch.setattr(juejin.http, "request", get)
    rows, _ = _retrieve("bilibili")
    items = normalize.normalize_source_items("bilibili", rows, *WINDOW)
    assert items[0].url == "https://www.bilibili.com/video/BV123"
    juejin.enrich_source_items(items, source="bilibili")
    comments = items[0].metadata["top_comments"]
    assert [(c["author"], c["excerpt"], c["score"]) for c in comments] == [("reader", "hello", 6)]


@pytest.mark.parametrize("source", ["weibo", "zhihu", "bilibili"])
def test_first_page_failure(monkeypatch, source):
    monkeypatch.setattr(juejin.http, "request", lambda *a, **kw: {})
    rows, artifact = _retrieve(source)
    assert not rows
    assert artifact["_source_outcome"]["detail"]
