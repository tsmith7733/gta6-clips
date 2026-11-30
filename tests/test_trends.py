"""Editor step 5: other channels' GTA 6 Shorts of the week, and where their trend notes go."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx

from gta6clips.editing.editor import EditBrief, brief_content
from gta6clips.insights import Insights, InsightsSettings, current_playbook, parse_trends, trend_notes
from gta6clips.live.dispatch import _title_trends
from gta6clips.trends import TrendReader, TrendSettings, gather, parse_duration, search_terms

from .test_insights import ANSWER, FakeAnalytics, FakePlaybookWriter, _reader, _uploaded
from .test_review import _clip

NOW = datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)


def _item(vid, title, *, views, duration="PT25S", channel="Clip Farm", published="2026-11-28T20:00:00Z", desc=""):
    return {"id": vid, "snippet": {"title": title, "channelTitle": channel, "channelId": "UC" + channel,
                                   "publishedAt": published, "description": desc, "tags": []},
            "contentDetails": {"duration": duration}, "statistics": {"viewCount": str(views), "likeCount": "10"}}


class FakeYouTube:
    """search.list and videos.list of the YouTube Data API."""

    def __init__(self, results: dict[str, list[str]], items: list[dict], *, quota_after: int | None = None):
        self.results, self.items, self.quota_after = results, {i["id"]: i for i in items}, quota_after
        self.searches: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        assert request.headers["Authorization"] == "Bearer tok"
        if request.url.path.endswith("/search"):
            if self.quota_after is not None and len(self.searches) >= self.quota_after:
                return httpx.Response(403, text='{"error": {"errors": [{"reason": "quotaExceeded"}]}}')
            self.searches.append(q)
            return httpx.Response(200, json={"items": [{"id": {"videoId": v}} for v in self.results.get(q["q"], [])]})
        ids = q["id"].split(",")
        return httpx.Response(200, json={"items": [self.items[i] for i in ids if i in self.items]})


def _trend_reader(fake: FakeYouTube) -> TrendReader:
    up = SimpleNamespace(http=httpx.Client(transport=httpx.MockTransport(fake.handler)), _token=lambda: "tok",
                         settings=SimpleNamespace(title="Roasted Clipz", key="roasted_clipz"))
    return TrendReader(up)


def test_search_terms_add_permitted_streamers_once():
    s = [SimpleNamespace(name="CaseOh", permission=True, priority=2),
         SimpleNamespace(name="Nope", permission=False, priority=1),
         SimpleNamespace(name="The Burnt Peanut", permission=True, priority=1)]
    terms = search_terms(TrendSettings(searches=("GTA 6", "gta 6")), s)
    assert terms == ["GTA 6", "The Burnt Peanut GTA 6", "CaseOh GTA 6"]
    assert search_terms(TrendSettings(streamer_searches=False), s) == list(TrendSettings.searches)


def test_parse_duration():
    assert parse_duration("PT1M5S") == 65 and parse_duration("PT59S") == 59 and parse_duration("P1DT1S") == 86401
    assert parse_duration("nonsense") is None


def test_gather_keeps_gta_shorts_fastest_growing_first_and_leaves_ours_out():
    fake = FakeYouTube({"GTA 6": ["a", "b", "c", "d", "ours"], "Peanut GTA 6": ["b", "e"]}, [
        _item("a", "GTA 6 cop chase goes wrong", views=1000, published="2026-11-24T20:00:00Z"),   # 6 days: 166/day
        _item("b", "Peanut crashes again", views=900, desc="#gta6"),                              # 2 days: 450/day
        _item("c", "GTA VI full mission", views=99999, duration="PT45M"),                         # not a Short
        _item("d", "Minecraft but funny", views=5000),                                            # not GTA
        _item("e", "GTA 6 glitch", views=50, channel="Roasted Clipz"),                            # our channel
        _item("ours", "GTA 6 our clip", views=10),                                                # our upload
    ])
    reader = _trend_reader(fake)
    videos, problems = gather(reader, ["GTA 6", "Peanut GTA 6"], TrendSettings(), now=NOW, exclude_ids={"ours"},
                              exclude_channel="Roasted Clipz")
    assert problems == [] and [v["id"] for v in videos] == ["b", "a"]
    assert videos[0]["found_by"] == ["GTA 6", "Peanut GTA 6"] and videos[0]["views_per_day"] == 450
    assert fake.searches[0]["videoDuration"] == "short" and fake.searches[0]["publishedAfter"] == "2026-11-23T20:00:00Z"
    assert reader.units == 201


def test_gather_stops_searching_when_the_quota_is_used_up():
    fake = FakeYouTube({"GTA 6": ["a"]}, [_item("a", "GTA 6 chase", views=10)], quota_after=1)
    videos, problems = gather(_trend_reader(fake), ["GTA 6", "x", "y"], TrendSettings(), now=NOW)
    assert [v["id"] for v in videos] == ["a"] and len(problems) == 1 and "quota" in problems[0]


TRENDS = {"summary": "Police chases lead.",
          "edit_notes": [{"text": "Open on the chase itself.", "evidence": ["b", "zzz"]},
                         {"text": "Made-up note", "evidence": ["zzz"]}],
          "title_notes": [{"text": "Name the streamer first.", "evidence": ["a"]}],
          "moments": [{"text": "Police chases", "evidence": ["a", "b"]}]}
VIDEOS = [{"id": "a", "title": "A", "channel": "C", "views": 1000, "seconds": 25},
          {"id": "b", "title": "B", "channel": "D", "views": 900, "seconds": 30}]


def test_trend_notes_must_cite_real_videos():
    t = parse_trends(TRENDS, VIDEOS)
    assert [x["text"] for x in t["edit_notes"]] == ["Open on the chase itself."]
    assert t["edit_notes"][0]["evidence"] == ["b"] and set(t["trend_videos"]) == {"a", "b"} and t["videos"] == 2
    assert parse_trends(TRENDS, []) == {"summary": "", "edit_notes": [], "title_notes": [], "moments": [],
                                        "videos": 0, "trend_videos": {}}


def test_the_weekly_run_sends_trends_to_claude_and_into_briefs_and_titles(conn, ck_state):
    _clip(ck_state, conn, 901)
    _uploaded(conn, 901, "yt1", "2026-11-27T15:00:00-06:00")
    writer = FakePlaybookWriter(dict(ANSWER, trends=TRENDS))
    seen = []

    def trends(c, now):
        seen.append(now)
        return VIDEOS, ["Trend search 'x' failed: boom"]
    ins = Insights(conn=conn, readers={"k": _reader(FakeAnalytics({"yt1": [50, 10, 9, 33.3, 0, 0, 0, 0]}))},
                   clipskitty_key="k", writer=writer, settings=InsightsSettings(), tz=ZoneInfo("America/Chicago"),
                   now=lambda: NOW, clock=time.time, trends=trends)
    ins.run()
    assert seen == [NOW] and writer.calls[0][2] == VIDEOS
    assert current_playbook(conn)["trends"]["summary"] == "Police chases lead."
    edit, titles = trend_notes(conn)
    assert edit == ["Open on the chase itself."] and titles == ["Name the streamer first."]
    assert "Name the streamer first." in _title_trends(conn)
    brief = EditBrief(clip_id=1, streamer="s", title="t", duration_s=10, frames=[], transcript=[], loud=[],
                      cam_box=None, trends=edit)
    assert "other channels' GTA 6 Shorts" in brief_content(brief)[-1]["text"]


def test_a_failing_trend_search_doesnt_stop_the_playbook(conn, ck_state):
    _clip(ck_state, conn, 901)
    _uploaded(conn, 901, "yt1", "2026-11-27T15:00:00-06:00")

    def trends(c, now):
        raise RuntimeError("not signed in")
    writer = FakePlaybookWriter(ANSWER)
    ins = Insights(conn=conn, readers={"k": _reader(FakeAnalytics({"yt1": [50, 10, 9, 33.3, 0, 0, 0, 0]}))},
                   clipskitty_key="k", writer=writer, settings=InsightsSettings(), tz=ZoneInfo("America/Chicago"),
                   now=lambda: NOW, clock=time.time, trends=trends)
    book = ins.run()
    assert writer.calls[0][2] == [] and book["trends"]["summary"] == "" and trend_notes(conn) == ([], [])
    assert _title_trends(conn) == ""


def test_each_search_gets_its_share_before_the_rest_fill_by_growth():
    from gta6clips.trends import fair_share
    vids = [{"id": f"b{i}", "found_by": ["broad"]} for i in range(6)] + [{"id": "s1", "found_by": ["CaseOh GTA 6"]}]
    assert [v["id"] for v in fair_share(vids, ["broad", "CaseOh GTA 6"], 4)] == ["b0", "b1", "b2", "s1"]
