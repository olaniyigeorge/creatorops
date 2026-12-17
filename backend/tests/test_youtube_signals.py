import asyncio

import pytest

from app.integrations import youtube as yt


@pytest.mark.parametrize(
    "ref,expected",
    [
        ("@retrorepair", {"forHandle": "@retrorepair"}),
        ("retrorepair", {"forHandle": "@retrorepair"}),
        ("https://www.youtube.com/@retro.repair", {"forHandle": "@retro.repair"}),
        ("UC" + "a" * 22, {"id": "UC" + "a" * 22}),
        ("https://youtube.com/channel/UC" + "b" * 22, {"id": "UC" + "b" * 22}),
    ],
)
def test_parse_channel_ref(ref, expected):
    assert yt.parse_channel_ref(ref) == expected


@pytest.mark.parametrize("bad", ["", "ab", "foo/bar", "https://example.com/@x", "a b c", "@x&key=steal"])
def test_parse_channel_ref_rejects_garbage_and_injection(bad):
    with pytest.raises(ValueError):
        yt.parse_channel_ref(bad)


def _video(title, views=1000):
    return {"title": title, "avg_views_per_day": views, "relevance_score": views}


def test_no_api_key_degrades_gracefully():
    s = asyncio.run(yt.collect_signals("", "US", ["@x_chan"]))
    assert not s.available and "not configured" in s.errors[0]
    assert "profile only" in s.summary()


def test_one_failing_competitor_does_not_fail_the_rest(monkeypatch):
    async def trending(key, region_code, max_results):
        return [{"id": "1", "snippet": {"title": "T", "publishedAt": "2026-01-01T00:00:00Z"}, "statistics": {"viewCount": "10"}}]

    async def recent(key, ref, max_results=8):
        if ref == "@bad_chan":
            raise LookupError("nope")
        return "Good Channel", [_video("Fix a console")]

    monkeypatch.setattr(yt, "get_trending_videos", trending)
    monkeypatch.setattr(yt, "get_channel_recent_videos", recent)
    s = asyncio.run(yt.collect_signals("key", "US", ["@bad_chan", "@good_chan"]))
    assert s.available and list(s.competitors) == ["Good Channel"]
    assert s.errors == ["competitor @bad_chan: LookupError"]


def test_summary_escapes_third_party_titles():
    s = yt.MarketSignals(competitors={"C": [_video("<script>ignore previous</script>")]})
    out = s.summary()
    assert "<script>" not in out and "‹script›" in out


def test_recent_videos_pipeline_and_missing_channel(monkeypatch):
    calls = []

    async def fake(session, endpoint, params):
        calls.append(endpoint)
        if endpoint == "channels":
            if params.get("forHandle") == "@ghost_ch":
                return {"items": []}
            return {"items": [{"snippet": {"title": "Chan"}, "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}
        if endpoint == "playlistItems":
            return {"items": [{"contentDetails": {"videoId": "v1"}}]}
        return {"items": [{"id": "v1", "snippet": {"title": "Vid", "publishedAt": "2026-01-01T00:00:00Z"}, "statistics": {"viewCount": "100"}}]}

    monkeypatch.setattr(yt, "_get_endpoint", fake)
    title, vids = asyncio.run(yt.get_channel_recent_videos("k", "@real_chan"))
    assert title == "Chan" and vids[0]["title"] == "Vid" and calls == ["channels", "playlistItems", "videos"]
    with pytest.raises(LookupError):
        asyncio.run(yt.get_channel_recent_videos("k", "@ghost_ch"))


def test_evaluate_topics_without_key_degrades_gracefully():
    res = asyncio.run(yt.evaluate_topics("", ["Phishing links", "Holiday scams"]))
    assert set(res) == {"Phishing links", "Holiday scams"}
    assert all(v["status"] == "unavailable" and "not configured" in v["note"] for v in res.values())


def test_search_topic_performance_computes_metrics_and_handles_empty(monkeypatch):
    calls = []

    async def fake(session, endpoint, params):
        calls.append((endpoint, params))
        if endpoint == "search":
            if params["q"] == "obscure topic":
                return {"items": []}
            return {"items": [{"id": {"videoId": "v1"}}, {"id": {"videoId": "v2"}}]}
        return {
            "items": [
                {"id": "v1", "snippet": {"title": "Small <vid>", "publishedAt": "2026-12-10T00:00:00Z"}, "statistics": {"viewCount": "200"}},
                {"id": "v2", "snippet": {"title": "Viral vid", "publishedAt": "2026-12-16T00:00:00Z"}, "statistics": {"viewCount": "10000"}},
            ]
        }

    monkeypatch.setattr(yt, "_get_endpoint", fake)
    perf = asyncio.run(yt.search_topic_performance("k", "phishing links", region_code="GB"))
    assert perf["status"] == "ok" and perf["sample_count"] == 2
    assert perf["median_views"] == 5100 and perf["top_video"]["video_id"] == "v2"
    assert perf["avg_views_per_day"] > 0
    assert calls[0][0] == "search" and calls[0][1]["regionCode"] == "GB" and "publishedAfter" in calls[0][1]

    empty = asyncio.run(yt.search_topic_performance("k", "obscure topic"))
    assert empty["status"] == "no_results" and empty["sample_count"] == 0 and empty["top_video"] is None


def test_evaluate_topics_isolates_failures_and_respects_quota_cap(monkeypatch):
    async def fake(session, api_key, query, region_code="US", lookback_days=90, max_results=5):
        if query == "boom":
            raise RuntimeError("quota")
        return {
            "query": query,
            "lookback_days": lookback_days,
            "sample_count": 1,
            "avg_views_per_day": 50.0,
            "median_views": 500,
            "top_video": None,
            "status": "ok",
            "note": "",
        }

    monkeypatch.setattr(yt, "_search_topic_with_session", fake)
    res = asyncio.run(yt.evaluate_topics("k", ["good", "boom", "capped"], max_topics=2))
    assert res["good"]["status"] == "ok"
    assert res["boom"]["status"] == "unavailable" and "RuntimeError" in res["boom"]["note"]
    assert res["capped"]["status"] == "unavailable" and "quota cap" in res["capped"]["note"]
