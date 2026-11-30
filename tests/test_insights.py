"""Editor step 4: the uploaded Shorts' YouTube numbers, the weekly playbook, and its way into edit briefs."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from gta6clips import db
from gta6clips.editing.editor import Answer, EditBrief, brief_content, spent_this_week
from gta6clips.insights import (AnalyticsReader, Insights, InsightsSettings, brief_notes, clip_facts, collect,
                                current_playbook, parse_playbook, stats_for, summarize_plan)
from gta6clips.publish.youtube_direct import YouTubeError

from .test_review import _clip

CHI = ZoneInfo("America/Chicago")
NOW = datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)
HEADERS = ["video", "views", "engagedViews", "averageViewDuration", "averageViewPercentage", "likes", "comments",
           "shares", "subscribersGained"]


class FakeAnalytics:
    """YouTube Analytics' reports endpoint: rows for the asked videos, from `numbers`."""

    def __init__(self, numbers: dict[str, list], *, engaged=True, api_off=False):
        self.numbers, self.engaged, self.api_off = numbers, engaged, api_off
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        self.requests.append(q)
        if self.api_off:
            return httpx.Response(403, text='{"error": {"errors": [{"reason": "accessNotConfigured"}]}}')
        metrics = q["metrics"].split(",")
        if "engagedViews" in metrics and not self.engaged:
            return httpx.Response(400, text="Unknown identifier (engagedViews) given in field parameters.metrics.")
        ids = q["filters"].removeprefix("video==").split(",")
        rows = []
        for vid in ids:
            if vid in self.numbers:
                full = dict(zip(HEADERS[1:], self.numbers[vid]))
                rows.append([vid] + [full[m] for m in metrics])
        return httpx.Response(200, json={"columnHeaders": [{"name": n} for n in ["video"] + metrics], "rows": rows})


def _reader(fake: FakeAnalytics) -> AnalyticsReader:
    up = SimpleNamespace(http=httpx.Client(transport=httpx.MockTransport(fake.handler)), _token=lambda: "tok",
                         settings=SimpleNamespace(title="Roasted Clipz", key="roasted_clipz"))
    return AnalyticsReader(up)


def _uploaded(conn, clip_id, yt, publish_at, *, channel="", edit_id=None):
    log_id = db.add_publish(conn, ck_clip_id=clip_id, publish_job_id=None, title=f"Clip {clip_id}",
                            publish_at=publish_at, channel=channel, edit_id=edit_id)
    db.update_publish(conn, log_id, state="uploaded", youtube_id=yt, actual_privacy="private")
    db.set_clip_status(conn, clip_id, "approved", note="approved")
    db.mark_published(conn, clip_id, "on YouTube")


def _edit(conn, clip_id, plan, *, experiment="", arm="", seconds=18.0):
    cur = conn.execute("INSERT INTO edits (ck_clip_id, state, path, plan, seconds, experiment, arm, created_at, "
                       "updated_at) VALUES (?, 'ready', 'x.mp4', ?, ?, ?, ?, ?, ?)",
                       (clip_id, json.dumps(plan), seconds, experiment, arm, time.time(), time.time()))
    conn.commit()
    return cur.lastrowid


PLAN = {"keep": [[0, 10]], "zooms": [{"start": 1}], "replays": [], "texts": [{"style": "slam"}], "grade": "none",
        "hook": {"text": "He parks a helicopter downtown", "style": "pop"}, "notes": ["n"]}


def test_reader_reads_the_report_and_does_without_engaged_views_if_refused():
    fake = FakeAnalytics({"a": [100, 40, 20, 90.5, 3, 0, 1, 2]}, engaged=False)
    stats = _reader(fake).video_stats(["a", "b"], NOW.date(), NOW.date())
    assert stats == {"a": {"views": 100, "averageViewDuration": 20, "averageViewPercentage": 90.5, "likes": 3,
                           "comments": 0, "shares": 1, "subscribersGained": 2}}
    assert fake.requests[0]["ids"] == "channel==MINE" and fake.requests[0]["dimensions"] == "video"


def test_reader_says_how_to_switch_the_api_on():
    with pytest.raises(YouTubeError, match="YouTube Analytics API"):
        _reader(FakeAnalytics({}, api_off=True)).video_stats(["a"], NOW.date(), NOW.date())


def test_collect_keeps_numbers_of_public_shorts_read_through_the_channels_sign_in(conn, ck_state):
    for cid in (901, 902, 903):
        _clip(ck_state, conn, cid)
    _uploaded(conn, 901, "yt1", "2026-11-27T15:00:00-06:00")                         # via Clips Kitty
    _uploaded(conn, 902, "yt2", "2026-11-28T20:00:00-06:00", channel="roasted_clipz")  # Claude's edit, direct
    _uploaded(conn, 903, "yt3", "2026-12-02T15:00:00-06:00")                         # not public yet
    fake = FakeAnalytics({"yt1": [200, 80, 15, 70.0, 5, 1, 2, 1]})
    done, problems = collect(conn, {"roasted_clipz": _reader(fake)}, clipskitty_key="roasted_clipz", now=NOW)
    assert (done, problems) == (2, [])
    assert len(fake.requests) == 1 and set(fake.requests[0]["filters"][7:].split(",")) == {"yt1", "yt2"}
    s = stats_for(conn, 901)
    assert s["views"] == 200 and s["kept_pct"] == 40.0 and s["through_date"] == "2026-11-30"
    assert stats_for(conn, 902)["views"] == 0 and stats_for(conn, 903) is None    # counted nothing yet / not public
    done, problems = collect(conn, {}, clipskitty_key="roasted_clipz", now=NOW)
    assert done == 0 and "isn't signed in" in problems[0]


def test_clip_facts_say_what_each_short_was(conn, ck_state):
    _clip(ck_state, conn, 901, start=100, end=130)
    _clip(ck_state, conn, 902)
    edit_id = _edit(conn, 902, PLAN, experiment="Shorter hooks", arm="test")
    _uploaded(conn, 901, "yt1", "2026-11-27T15:00:00-06:00")
    _uploaded(conn, 902, "yt2", "2026-11-30T12:00:00-06:00", edit_id=edit_id)
    collect(conn, {"k": _reader(FakeAnalytics({"yt1": [50, 10, 9, 33.3, 0, 0, 0, 0],
                                               "yt2": [8, 6, 20, 111.0, 1, 0, 0, 0]}))}, clipskitty_key="k", now=NOW)
    a, b = clip_facts(conn, now=NOW, tz=CHI, min_days_live=2)
    assert a["version"] == "original" and a["seconds"] == 30 and a["posted"] == "Fri 15:00" and a["kept_watching_pct"] == 20.0
    assert "edit" not in a and not a.get("young")
    assert b["version"] == "Claude's edit" and b["seconds"] == 18 and b["young"] is True
    assert b["edit"] == {"zooms": 1, "texts": 1, "texts_styles": ["slam"], "hook": "He parks a helicopter downtown",
                         "hook_style": "pop"}
    assert (b["experiment"], b["arm"]) == ("Shorter hooks", "test")


def test_summarize_plan_leaves_out_empty_moves():
    assert summarize_plan({"keep": [1], "replays": [], "grade": "punchy", "music": {"track": "lofi"}}) == \
        {"grade": "punchy", "music": "lofi"}


class FakePlaybookWriter:
    def __init__(self, data):
        self.data, self.calls = data, []

    def write(self, facts, previous, trends=None):
        self.calls.append((facts, previous, trends))
        return Answer(self.data, "claude-opus-5-5", 20_000, 1_500)


ANSWER = {"summary": "Two Shorts so far; the edited one held viewers better.",
          "lessons": [{"text": "Open on the crash itself.", "confidence": "low", "evidence": [901, 999]},
                      {"text": "", "confidence": "high", "evidence": []}],
          "previous_experiment": {"verdict": "adopt", "why": "nothing ran"},
          "experiment": {"name": "Shorter hooks", "change": "Keep the hook under 5 words.",
                         "measure": "kept_watching_pct", "why": "hooks look long"}}


def _insights(conn, writer, fake=None, clock=None):
    fake = fake or FakeAnalytics({"yt1": [50, 10, 9, 33.3, 0, 0, 0, 0]})
    return Insights(conn=conn, readers={"k": _reader(fake)}, clipskitty_key="k", writer=writer,
                    settings=InsightsSettings(), tz=CHI, now=lambda: NOW, clock=clock or time.time)


def test_the_weekly_run_keeps_a_checked_playbook_and_pays_from_the_editors_budget(conn, ck_state):
    _clip(ck_state, conn, 901)
    _uploaded(conn, 901, "yt1", "2026-11-27T15:00:00-06:00")
    writer = FakePlaybookWriter(ANSWER)
    ins = _insights(conn, writer)
    assert ins.due()
    book = ins.run()
    assert book["lessons"] == [{"text": "Open on the crash itself.", "confidence": "low", "evidence": [901]}]
    assert book["previous_experiment"]["verdict"] == "none"            # nothing was running
    assert book["experiment"]["name"] == "Shorter hooks"
    assert current_playbook(conn)["summary"].startswith("Two Shorts") and not ins.due()
    assert spent_this_week(conn) == pytest.approx(0.11)                # counted as an edit cost
    assert writer.calls[0][1] is None


def test_a_continued_experiment_stays_the_one_that_ran():
    previous = {"experiment": {"name": "Shorter hooks", "change": "Keep the hook under 5 words.", "measure": "m",
                               "why": "w"}}
    data = dict(ANSWER, previous_experiment={"verdict": "continue", "why": "only 3 Shorts"},
                experiment={"name": "Something else", "change": "x", "measure": "y", "why": "z"})
    book = parse_playbook(data, [{"clip": 901}], previous)
    assert book["experiment"] == previous["experiment"] and book["previous_experiment"]["name"] == "Shorter hooks"


def test_no_numbers_yet_means_no_playbook(conn):
    from gta6clips.insights import InsightsError
    with pytest.raises(InsightsError, match="No uploaded Short"):
        _insights(conn, FakePlaybookWriter(ANSWER)).run()


def test_lessons_go_into_every_brief_and_the_experiment_into_half(conn, ck_state):
    _clip(ck_state, conn, 901)
    _uploaded(conn, 901, "yt1", "2026-11-27T15:00:00-06:00")
    _insights(conn, FakePlaybookWriter(ANSWER)).run()
    lessons, exp, name, arm = brief_notes(conn, 1000)
    assert lessons == ["Open on the crash itself. (confidence: low)"]
    assert (exp, name, arm) == ("Keep the hook under 5 words.", "Shorter hooks", "test")
    assert brief_notes(conn, 1001)[1:] == ("", "Shorter hooks", "control")
    brief = EditBrief(clip_id=1000, streamer="s", title="t", duration_s=10, frames=[], transcript=[], loud=[],
                      cam_box=None, playbook=lessons, experiment=exp)
    text = brief_content(brief)[-1]["text"]
    assert "YouTube numbers say" in text and "Open on the crash itself" in text and "under 5 words" in text


def test_no_playbook_changes_nothing_in_the_brief(conn):
    assert brief_notes(conn, 1000) == ([], "", "", "")
