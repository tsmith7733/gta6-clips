"""Editor v2: finding moments, close-up contact sheets, the beat sheet and moves held to beats."""

from __future__ import annotations

import io
import json

import pytest

from gta6clips.editing import parse_plan
from gta6clips.editing.beats import (Moment, anchor_problems, beat_notes, burst_times, chat_moments, contact_sheet,
                                     find_moments, motion_moments, overview_times, parse_beats)
from gta6clips.editing.editor import Answer, brief_content
from gta6clips.editing.moments import LoudMoment
from .test_editor import FakeWriter, _editor, _plan, _source, needs_ffmpeg


def test_motion_finds_events_but_not_cuts():
    values = [4.0] * 100
    values[30] = 40.0                       # one frame, calm either side: a cut in the video
    values[60:64] = [20, 30, 25, 18]        # several frames of big change: a crash
    found = motion_moments(values)
    assert [m.at for m in found] == [6.1]


def test_chat_spikes_and_merged_moments():
    times = [1.0, 9.0] + [12.2 + i * 0.1 for i in range(9)]
    (spike,) = chat_moments(times, 20)
    assert spike.at == 13.0 and "9 messages" in spike.why[0]
    moments = find_moments([LoudMoment(12.4, 13.0, 12.6, 7.0), LoudMoment(2.0, 2.5, 2.2, 5.0)],
                           [Moment(12.9, ("sudden picture change",), 4.0)], [spike], 20)
    crash = next(m for m in moments if abs(m.at - 12.9) < 0.01)   # timed by the picture change
    assert len(crash.why) == 3 and crash.score > max(m.score for m in moments if m is not crash)
    assert [m.at for m in moments] == sorted(m.at for m in moments)


def test_sheets_and_times():
    from PIL import Image

    tile = io.BytesIO()
    Image.new("RGB", (270, 480), (90, 120, 200)).save(tile, "JPEG")
    sheet = Image.open(io.BytesIO(contact_sheet([(t, tile.getvalue()) for t in burst_times(10, 30)], 4, 270,
                                                mark=10.0)))
    assert sheet.size == (1080, 960)
    assert sheet.getpixel((270 + 2, 480 + 2))[:2] == pytest.approx((255, 221), abs=40)   # the yellow tile (6th)
    assert burst_times(0.5, 30) == [0.0, 0.25, 0.5, 0.75, 1.0] and len(overview_times(30)) == 20


BEATS = {"story": "He flies a plane into the trees.", "verdict": "edit", "why": "slow start",
         "beats": [{"kind": "setup", "start": 2, "end": 5, "at": 3, "what": "takes off", "evidence": "seen"},
                   {"kind": "payoff", "start": 8, "end": 9, "at": 8.4, "what": "nose-dives into trees", "evidence": "both"},
                   {"kind": "punchline", "start": 12, "end": 14, "at": 12.5, "what": "'let's take a cab'", "evidence": "heard"},
                   {"kind": "dead", "start": 15, "end": 19, "at": 15, "what": "wreck sits there", "evidence": "seen"},
                   {"kind": "nonsense", "start": 1, "end": 2, "at": 1, "what": "", "evidence": "seen"}]}


def test_moves_must_sit_on_beats():
    beats = parse_beats(BEATS, 20)
    assert [b.kind for b in beats] == ["setup", "payoff", "punchline", "dead"]
    good = parse_plan(_plan(zooms=[{"start": 12.2, "end": 13.5, "target": "cam", "scale": 2.0}],
                            replays=[{"start": 7.8, "end": 9.2, "speed": 0.5, "target": "game", "scale": 1.2}],
                            flashes=[8.4], speeds=[{"start": 15, "end": 19, "speed": 2, "ramp": True}]), 20)
    assert anchor_problems(good, beats) == []
    bad = parse_plan(_plan(zooms=[{"start": 12.2, "end": 13.5, "target": "game", "scale": 1.3}],
                           flashes=[3.0], stickers=[{"start": 16, "end": 17, "kind": "emoji", "emoji": "skull",
                                                     "x": 0.5, "y": 0.6, "size": "m"}],
                           texts=[{"start": 10.0, "end": 11.0, "text": "uh oh", "position": "top", "size": "m"}],
                           speeds=[{"start": 7, "end": 10, "speed": 2, "ramp": True}]), 20)
    problems = " | ".join(anchor_problems(bad, beats))
    assert "game zoom at 12.2-13.5 s isn't on a beat you saw" in problems      # the punchline was only heard
    assert "flash at 3.0 s isn't on a payoff" in problems
    assert "sticker at 16.0 s" in problems                                       # a dead stretch is no beat
    assert "text 'uh oh'" in problems and "fast-forward" in problems
    notes = beat_notes(BEATS, beats)
    assert notes[0].startswith("What happens: He flies") and len(notes) == 4


class BeatWriter(FakeWriter):
    def __init__(self, answers):
        super().__init__(ok=True)
        self.answers = list(answers)

    def plan(self, brief, problem=""):
        self.briefs.append(brief)
        self.problems.append(problem)
        return Answer(self.answers.pop(0), "claude-opus-5-5", 10_000, 2_000)


@needs_ffmpeg
def test_moves_off_their_beats_go_back_and_a_clip_can_be_left_alone(tmp_path):
    beats = {"story": "He yells at a cop.", "why": "",
             "beats": [{"kind": "reaction", "start": 1, "end": 3, "at": 2, "what": "he screams", "evidence": "heard"}]}
    off = dict(beats, verdict="edit", plan=_plan(zooms=[{"start": 4, "end": 5, "target": "cam", "scale": 2.0}]))
    on = dict(beats, verdict="edit", plan=_plan(zooms=[{"start": 1.5, "end": 3, "target": "cam", "scale": 2.0}],
                                                 notes=["punch on his scream"]))
    writer = BeatWriter([off, on])
    editor = _editor(tmp_path, writer, src=_source(tmp_path))
    result = editor.edit(7)
    assert result.state == "ready", result.error
    assert "sit on a beat" in writer.problems[1] and "zoom at 4.0-5.0 s" in writer.problems[1]
    assert result.notes[:2] == ["What happens: He yells at a cop.", "Beat, reaction at 2.0 s (heard): he screams"]
    brief = writer.briefs[0]
    assert brief.overview and not brief.frames                      # contact sheets, not loose frames
    texts = " ".join(b["text"] for b in brief_content(brief) if b["type"] == "text")
    assert "Overview sheet 1" in texts
    row = editor.conn.execute("SELECT plan FROM edits WHERE id = ?", (result.edit_id,)).fetchone()
    assert json.loads(row["plan"])["zooms"][0]["start"] == 1.5

    leave = BeatWriter([dict(beats, verdict="leave", why="it already ends on his scream", plan=_plan())])
    editor.writer = leave
    left = editor.edit(7)
    assert left.state == "unedited" and "already ends on his scream" in left.notes[0]
    row = editor.conn.execute("SELECT state, path FROM edits WHERE id = ?", (left.edit_id,)).fetchone()
    assert row["state"] == "unedited" and not row["path"]
