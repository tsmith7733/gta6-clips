"""Claude as the editor: it writes an edit plan for a clip, we render it, it looks at the result and
fixes what's wrong once, and the edit waits on the review page next to the original.

Every Claude call is priced from its usage and logged in `llm_usage`, and no new edit starts once
the last 7 days' editor spending plus one edit's worth would pass `editor.weekly_budget_usd`.
The owner's notes from the review page (`editor_feedback`) go into every later plan, so the
editor learns the owner's taste. Nothing here uploads anything.
"""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from ..media import _popen_kwargs
from . import beats as beatlib
from .moments import LoudMoment, measure_moments
from .plan import EditPlan, PlanError, parse_plan, plan_schema
from .render import RenderError, build_shots, effect_ranges, out_time, render, sound_events, sticker_runs
from .sounds import SoundLibrary

log = logging.getLogger(__name__)

# Dollars per million tokens (input, output), from Anthropic's price list (Nov 2026).
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (3.0, 15.0),
          "claude-fable-5-2": (8.0, 40.0)}
EDIT_ESTIMATE_USD = 0.40        # what one edit (plan + check + a fix) may cost, kept back before starting
FRAMES = 12                     # frames of the clip in a brief without contact sheets (tests)
FRAME_WIDTH = 360
STALE_WORK_S = 30 * 60          # an edit still 'working' after this was interrupted
INTERRUPTED = "interrupted (the watcher or the PC stopped mid-edit)"


def price(model: str, input_tokens: int, output_tokens: int) -> float:
    inp, out = next((v for k, v in PRICES.items() if model.startswith(k)), PRICES["claude-opus-5-5"])
    return (input_tokens * inp + output_tokens * out) / 1_000_000


def record_usage(conn: sqlite3.Connection, *, model: str, purpose: str, clip_id: int | None,
                 input_tokens: int, output_tokens: int, now: float | None = None) -> float:
    cost = price(model, input_tokens, output_tokens)
    conn.execute("INSERT INTO llm_usage (at, model, purpose, clip_id, input_tokens, output_tokens, cost_usd) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", (now or time.time(), model, purpose, clip_id, input_tokens,
                                                  output_tokens, cost))
    conn.commit()
    return cost


def spent_this_week(conn: sqlite3.Connection, *, purpose_prefix: str = "edit", now: float | None = None) -> float:
    since = (now or time.time()) - 7 * 86400
    row = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage WHERE at >= ? AND purpose LIKE ?",
                       (since, purpose_prefix + "%")).fetchone()
    return float(row[0])


EDIT_PROMPT = """\
You are the editor for a YouTube Shorts channel that posts clips of streamers playing GTA 6 (Grand \
Theft Auto VI), and some of their other games (the brief then names the game). Each clip is already a finished vertical 1080x1920 Short made by another tool: the \
game fills the frame, the streamer's webcam (or avatar) sits in a box, and it may already have \
captions burned in. Most clips are already decent. Your job is to make the moment land harder, not \
to decorate: an edit that adds nothing is worse than no edit. The owner compared earlier edits with \
the originals and found the moves random (a zoom, a boom, an emoji or a replay on every clip, often \
on moments the editor never saw), so restraint and precision matter more than variety.

What you get (all times are seconds of the clip):
- Overview sheets: the whole clip, one frame every 1.5 s; each tile is labelled with its second.
- Close-ups: for each moment our signals flagged, 8 frames a quarter second apart, the flagged \
instant in yellow. The flags are only hints: "loud" may be him just talking loudly, a "picture \
change" may be a camera turn, chat reacts to things a few seconds earlier. Use the close-ups to find \
the exact second something happens, and say so when a flag is nothing.
- The transcript (words with their timing), the loud moments, and the live chat (already moved back \
by its lag).

First write the beat sheet, then the plan:
- story: one or two sentences: what happens and why it's funny, impressive or dumb.
- beats: the moments that make the clip work, in order. kind: "setup" (what leads to it), "payoff" \
(the thing that happens: the crash, the fail, the stunt), "reaction" (his reaction), "punchline" (the \
funny line), "dead" (a stretch where nothing happens: driving, menus, waiting). start/end, and "at": \
the exact second of it. what: what you actually SAW (in which tile) or HEARD (which words), \
concretely. evidence: "seen" (you see it in a frame), "heard" (only from the transcript or the \
loudness), "both". Only list what you can point to; never guess what happens between frames you \
weren't shown.
- verdict: "leave" when the clip already lands (it starts close to the action, the moment is clear, \
it ends on the reaction or punchline) and no move would clearly improve it; "edit" otherwise. why: \
one line. Leaving a good clip alone is a good answer. With "leave", the plan's moves are all empty.

The plan (the rules are checked, and a plan that breaks them is sent back):
- Every move sits on a beat (it starts within half a second of one). Visual moves (a game or box \
zoom, a replay, a freeze, a sticker, an effect) only on beats you saw; a replay and a flash only on a \
payoff you saw. A punch-in on his face, a text or a sound can sit on a beat you only heard.
- Trimming is usually the biggest win: start close to the setup (viewers swipe in the first 2 s), \
cut dead stretches, end right after the reaction or punchline.
- After trimming, usually 1-3 moves; more only when the clip has several real beats. Each move has a \
note saying which beat it serves and what the viewer gets from it that the original didn't give. If \
you can't say that, leave the move out. There's no standard recipe: no colour grade, emoji, boom or \
replay by default.

The moves:
- keep: the ranges to keep, in order. Empty list = keep the whole clip.
- zooms: target "cam" (his face/avatar box: his reaction or his line), "game" (the middle of the \
game) or "box" [x, y, w, h] (fractions of the frame: something you saw in a tile). scale 1.2-2.2 \
(cam around 1.8-2.2, game 1.2-1.5). style "punch" (cuts straight in on the beat, 0.8-3 s), "smooth" \
(eases in and out, to sit on a reaction or line, 1.5-4 s) or "push" (a slow push-in building to a \
payoff, 2-5 s, ending on it). shake: true only for a big impact or a scream. Zooms may not overlap.
- speeds: slower (0.3-0.8: the impact itself, without stopping like a replay) or faster (1.25-4: a \
dead stretch you'd rather fly through than cut). ramp: true eases in and out. The sound changes speed \
too, so never over his words, and never fast over a payoff or punchline. Speeds may not overlap.
- transitions: on a cut between kept ranges ("at" = the end of a kept range that isn't the last): \
"whip" or "zoom", only where the cut jumps in time or place.
- replays: a slow-motion second look at a payoff you saw (1-4 s of it, speed 0.4-0.6), inserted \
after it (`after`, -1 for its end). Only when it's too fast to catch the first time.
- freezes: a frame held 0.4-1 s with a short label, on the exact frame before or of a payoff (push: \
true pushes in while frozen). At most one.
- effects: "glitch", "rgb_split" (0.3-1 s on an impact), "bw" (the "it's over" moment), "vignette", \
"pop" (colour on the payoff). A freeze or replay can take one over all of it.
- grade: "none" unless the footage needs it ("punchy", "warm", "cool", "cinematic").
- stickers: for 0.8-3 s at a point x, y (fractions of the frame as seen in the tiles, before any \
zoom): "emoji" (centred there; a name from the schema), "arrow" (its tip on the point) or "circle" \
(around it) on something you can see in a tile at that time. size s, m, l. Never over his face box \
or a text, not during a smooth or push zoom or a pushed freeze.
- texts: 1-5 words that add something the viewer wouldn't get (a label, a count, a punchline), not a \
transcript, and not when the clip already has burned-in captions there. position "top", "middle" or \
"bottom"; size s, m or l; 1-3 s; style "pop", "slam", "words", "shake" or "plain"; highlight: one or \
two of its words in yellow, or "".
- flashes: a white flash on the exact second of an impact you saw.
- hook: text for the first 1.5-3 s that teases the payoff (2-7 words, no lies), with a style and \
highlight like a text; "" text for none.
- notes: one short line per move: the beat, and why.

Sound, when you're given a sound list (only ids from that list): sounds at a second ("at", volume \
0.2-1.0), and replays, freezes and texts can take a "sound" as they start. An impact sound goes on \
the exact frame of a hit you saw; never over his words, and at most 3 in a clip. Music only for a \
montage or a slow clip that needs energy, never under a talky one.

No story spoilers in any text. Plain English, no emoji or hashtags in texts. The edit stays under 60 \
seconds where possible (never over 90).
"""

CHECK_PROMPT = """\
You edited a GTA 6 Short (see the plan) and it has been rendered. You now see frames from the edited \
video, each at a moment where one of your moves should be visible. Check them like a picky editor:
- does each punch-in land on what it should (his face/avatar for "cam", the action for "game"), not on \
empty game or half a face?
- is every text readable, not cut off at the edges, and not covering his face or the action?
- does the hook make sense on its first frame? (Texts animate in: one may still be growing, or in \
"words" style missing its last words, in a frame right at its start.)
- anything that looks broken (black frames, a wrong crop, text over text)?
- is every sticker on its thing: an arrow's tip on what it points at, a circle around it, an emoji not covering his face, the action or a text? Move its x, y in the fix if not (stickers pop in, so one may still be small in a frame right at its start).
Transitions are blurred on purpose, and a smooth or push zoom may be mid-way in a frame. Glitch, \
colour-split, black-and-white and grain are effects you chose, not damage; judge only whether they \
land where they should and don't hide the action.
You can't hear the edit, so keep its sounds and music as they are unless a fix moves the moment they \
belong to (then move them with it).
Answer ok=true if it's good enough to show the owner. Otherwise list the problems and give a fixed \
plan (the whole plan, same moves and rules as before). Only change what's wrong.
"""

# The fixed plan comes back as JSON text, not as a nested schema: the plan schema inside another one
# made the API refuse the check ("compiled grammar is too large", 2026-11-25, with the motion moves).
# parse_plan checks it all the same, and an unusable fix keeps the first render.
CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "problems": {"type": "array", "items": {"type": "string"}},
        "fixed_plan_json": {"type": "string"},
    },
    "required": ["ok", "problems", "fixed_plan_json"],
    "additionalProperties": False,
}


def fixed_plan(answer: dict) -> dict | None:
    """The self-check's fixed plan, or None (no fix, or text that isn't a JSON object)."""
    if isinstance(answer.get("fixed_plan"), dict):          # older answers, and the tests' fakes
        return answer["fixed_plan"]
    return json_object(answer.get("fixed_plan_json") or "")


class EditorError(Exception):
    """No usable edit came out (the message says why)."""


@dataclass
class EditBrief:
    clip_id: int
    streamer: str
    title: str
    duration_s: float
    frames: list[tuple[float, bytes]]
    transcript: list[tuple[float, float, str]]
    loud: list[LoudMoment]
    cam_box: list[float] | None
    context: str = ""                       # what Clips Kitty / our notes know (a compilation's parts)
    owner_notes: list[str] = field(default_factory=list)   # the owner's suggestions, newest first
    request: str = ""                       # the owner's note for this clip
    sounds: str = ""                        # the sound library, described (SoundLibrary.describe)
    sfx_ids: tuple[str, ...] = ()
    music_ids: tuple[str, ...] = ()
    overview: list[bytes] = field(default_factory=list)     # contact sheets of the whole clip
    bursts: list[tuple[beatlib.Moment, bytes]] = field(default_factory=list)   # close-ups of each moment
    chat: list[tuple[float, str]] = field(default_factory=list)   # (clip seconds, message), lag taken off
    playbook: list[str] = field(default_factory=list)   # lessons from the channel's numbers (insights.py)
    experiment: str = ""                    # this week's experiment, for clips in its test arm
    experiment_name: str = ""
    arm: str = ""                           # test | control | '' (no experiment running)
    trends: list[str] = field(default_factory=list)   # what other channels' GTA 6 Shorts show (trends.py)
    game: str = "GTA 6"                    # games.Game.name of the clip's stream

    def schema(self) -> dict:
        return plan_schema(self.sfx_ids, self.music_ids)

    def answer_schema(self) -> dict:
        """The beat sheet, the verdict and the plan, in that order."""
        s = {"type": "string"}
        beat = {"type": "object", "properties": {
            "kind": {"type": "string", "enum": list(beatlib.BEAT_KINDS)}, "start": {"type": "number"},
            "end": {"type": "number"}, "at": {"type": "number"}, "what": s,
            "evidence": {"type": "string", "enum": list(beatlib.EVIDENCE)}},
            "required": ["kind", "start", "end", "at", "what", "evidence"], "additionalProperties": False}
        return {"type": "object", "properties": {
            "story": s, "beats": {"type": "array", "items": beat},
            "verdict": {"type": "string", "enum": ["edit", "leave"]}, "why": s, "plan": self.schema()},
            "required": ["story", "beats", "verdict", "why", "plan"], "additionalProperties": False}


@dataclass
class Answer:
    data: dict
    model: str
    input_tokens: int
    output_tokens: int
    error: str = ""             # a plan that couldn't be read (sent back to Claude like a refused plan)


def json_object(text: str) -> dict | None:
    """The JSON object in an answer, also inside a ```json fence or with words around it; else None."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    for candidate in (text, text[text.find("{"): text.rfind("}") + 1] if "{" in text else ""):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


class PlanWriter(Protocol):
    def plan(self, brief: EditBrief, problem: str = "") -> Answer: ...

    def check(self, brief: EditBrief, plan: dict, frames: list[tuple[float, str, bytes]]) -> Answer: ...


def _image(jpeg: bytes) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(jpeg).decode("ascii")}}


CHAT_LINES = 80


def brief_content(brief: EditBrief) -> list[dict]:
    content: list[dict] = []
    for n, sheet in enumerate(brief.overview, start=1):
        content += [{"type": "text", "text": f"Overview sheet {n} (one frame every 1.5 s, each tile labelled):"},
                    _image(sheet)]
    for m, sheet in brief.bursts:
        content += [{"type": "text", "text": f"Close-up around {m.at:.2f} s ({', '.join(m.why)}): 8 frames a "
                     "quarter second apart, the flagged instant in yellow:"}, _image(sheet)]
    for t, jpeg in brief.frames:
        content += [{"type": "text", "text": f"Frame at {t:.1f} s:"}, _image(jpeg)]
    lines = "\n".join(f"[{a:.1f}-{b:.1f}] {text}" for a, b, text in brief.transcript) or "(no speech)"
    loud = "\n".join(f"{m.start:.1f}-{m.end:.1f} s (loudest {m.peak:.1f} s), {m.over_db:.0f} dB over normal"
                     for m in sorted(brief.loud, key=lambda m: m.start)) or "(none)"
    cam = (f"[{', '.join(f'{x:.2f}' for x in brief.cam_box)}] (x, y, w, h as fractions of the frame)"
           if brief.cam_box else "unknown (no webcam box: don't use target cam)")
    text = (f"Streamer: {brief.streamer}\n"
            + (f"Game: {brief.game} (not GTA 6: the channel also posts this streamer's other games)\n"
               if brief.game != "GTA 6" else "")
            + f"Clip title: {brief.title}\nClip length: {brief.duration_s:.1f} s\n"
            f"Webcam box: {cam}\n")
    if brief.context:
        text += f"\nAbout this clip:\n{brief.context}\n"
    text += f"\nTranscript (seconds of the clip):\n{lines}\n\nLoud moments (he yells, something bangs):\n{loud}\n"
    if brief.chat:
        step = max(1, len(brief.chat) // CHAT_LINES)
        text += f"\nLive chat ({len(brief.chat)} messages" + (f", every {step}th shown" if step > 1 else "") + \
            "):\n" + "\n".join(f"[{t:.1f}] {m[:80]}" for t, m in brief.chat[::step]) + "\n"
    text += (f"\n{brief.sounds}\n" if brief.sounds else "\n(No sound library: don't use sounds or music.)\n")
    if brief.playbook:
        text += ("\nWhat the channel's YouTube numbers say so far (weigh each by its confidence; the owner's "
                 "suggestions below win where they disagree):\n" + "\n".join(f"- {n}" for n in brief.playbook) + "\n")
    if brief.trends:
        text += ("\nWhat's drawing views in other channels' GTA 6 Shorts this week (ideas only, weaker than "
                 "the channel's own numbers above; use one where this clip fits it):\n" +
                 "\n".join(f"- {n}" for n in brief.trends) + "\n")
    if brief.experiment:
        text += ("\nThis week's experiment (this clip is in its test group, so do it where the clip allows; "
                 f"say in your notes how you did):\n{brief.experiment}\n")
    if brief.owner_notes:
        text += "\nThe channel owner's suggestions from earlier edits (follow them):\n" + \
            "\n".join(f"- {n}" for n in brief.owner_notes) + "\n"
    if brief.request:
        text += f"\nThe owner's note for THIS clip (most important):\n{brief.request}\n"
    content.append({"type": "text", "text": text})
    return content


class ClaudePlanWriter:
    """PlanWriter backed by the Claude API (Opus by default). Reads ANTHROPIC_API_KEY from the environment."""

    def __init__(self, model: str = "claude-opus-5-5", effort: str = "medium", client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self._client = client
        self.model = model
        self.effort = effort

    def _ask(self, system: str, content: list[dict], schema: dict, *, strict: bool = True) -> Answer:
        """strict: the answer is held to `schema` (structured output). Otherwise the schema is in the
        prompt and the answer is JSON text: the plan schema grew past what the API compiles ("compiled
        grammar is too large", 2026-11-25), and parse_plan checks every plan anyway."""
        import anthropic

        output = {"effort": self.effort}
        if strict:
            output["format"] = {"type": "json_schema", "schema": schema}
        else:
            content = content + [{"type": "text", "text": "Answer with only one JSON object, no other "
                                  "text, following this JSON Schema (every field is required; use [] for none, "
                                  "\"\" for an unused effect, sound, track or hook, -1 for a replay's default "
                                  "`after`):\n" + json.dumps(schema, separators=(",", ":"))}]
        try:
            response = self._client.beta.messages.create(
                model=self.model, max_tokens=16000, system=system,
                messages=[{"role": "user", "content": content}],
                output_config=output,
                betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except anthropic.AuthenticationError as exc:
            raise EditorError("The Claude API key in .env (ANTHROPIC_API_KEY) was rejected") from exc
        except anthropic.RateLimitError as exc:
            raise EditorError("Claude API rate limit reached; trying again later") from exc
        except anthropic.APIStatusError as exc:
            raise EditorError(f"Claude API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise EditorError("Couldn't reach the Claude API (network)") from exc
        usage = response.usage
        answer = Answer({}, getattr(response, "model", None) or self.model,
                        int(getattr(usage, "input_tokens", 0) or 0) + int(getattr(usage, "cache_read_input_tokens", 0) or 0)
                        + int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
                        int(getattr(usage, "output_tokens", 0) or 0))
        if response.stop_reason == "refusal":
            raise EditorError("Claude declined to edit this clip")
        if response.stop_reason == "max_tokens":
            raise EditorError("Claude's answer was cut off (max_tokens)")
        text = next((b.text for b in response.content if b.type == "text"), "")
        data = json_object(text)
        if data is None:
            if strict:
                raise EditorError(f"Claude returned invalid JSON: {text[:200]!r}")
            answer.error = f"your answer wasn't one valid JSON object (it began {text[:80]!r})"
        else:
            answer.data = data
        return answer

    def plan(self, brief: EditBrief, problem: str = "") -> Answer:
        content = brief_content(brief)
        if problem:
            content.append({"type": "text", "text": f"Your last answer was refused: {problem}. Write it again."})
        return self._ask(EDIT_PROMPT, content, brief.answer_schema(), strict=False)

    def check(self, brief: EditBrief, plan: dict, frames: list[tuple[float, str, bytes]]) -> Answer:
        content: list[dict] = [{"type": "text", "text": f"Clip title: {brief.title}\nClip length: "
                                f"{brief.duration_s:.1f} s\nWebcam box: {brief.cam_box}\n\nYour plan:\n"
                                f"{json.dumps(plan)}\n\nFrames of the edited video:"}]
        for t, what, jpeg in frames:
            content += [{"type": "text", "text": f"At {t:.1f} s of the edit (should show: {what}):"}, _image(jpeg)]
        content.append({"type": "text", "text": "If it needs fixing, fixed_plan_json is the whole fixed plan as "
                        "JSON, with the same fields as your plan above; otherwise an empty string."})
        return self._ask(CHECK_PROMPT, content, CHECK_SCHEMA)


def frames_at(ffmpeg: Path, media: Path, times: list[float], width: int = FRAME_WIDTH) -> list[tuple[float, bytes]]:
    out = []
    for t in times:
        proc = subprocess.run([str(ffmpeg), "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, t):.2f}",
                               "-i", str(media), "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "5",
                               "-f", "image2pipe", "-vcodec", "mjpeg", "-"], capture_output=True, **_popen_kwargs())
        if proc.returncode == 0 and proc.stdout:
            out.append((round(t, 2), proc.stdout))
    return out


def check_points(plan: EditPlan, duration_s: float, cam_box=None, limit: int = 10) -> list[tuple[float, str]]:
    """Moments of the edited video worth looking at, with what each should show."""
    shots = build_shots(plan, duration_s, cam_box)
    points: list[tuple[float, str]] = []
    if plan.hook:
        points.append((min(1.0, plan.hook.seconds * 0.6), f"the hook text '{plan.hook.text}'"))
    for z in plan.zooms:
        if z.style == "push":   # look where it ends up
            points.append((out_time(shots, z.end - 0.1), f"the end of a slow push-in ({z.scale:.1f}x) on the {z.target}"))
        else:
            kind = "punch-in" if z.style == "punch" else "smooth zoom"
            points.append((out_time(shots, (z.start + z.end) / 2), f"a {z.scale:.1f}x {kind} on the {z.target}"))
    for t in plan.texts:
        points.append((out_time(shots, (t.start + t.end) / 2), f"the text '{t.text}' at the {t.position}"))
    for a, b, kind in effect_ranges(plan, shots):
        points.append(((a + b) / 2, f"the {kind.replace('_', ' ')} effect"))
    for run in sticker_runs(plan, shots):
        st = run.sticker
        what = f"the {st.emoji} emoji sticker" if st.kind == "emoji" else f"the {st.kind} sticker"
        points.append((min(run.start + 0.6, (run.start + run.end) / 2), f"{what} at x={st.x:.2f}, y={st.y:.2f}"))
    clock = 0.0
    for s in shots:
        if s.replay or s.kind == "freeze":
            what = "a frozen frame" if s.kind == "freeze" else "a slow replay"
            points.append((clock + s.seconds / 2, what + (f" labelled '{s.label}'" if s.label else "")))
        clock += s.seconds
    points.sort()
    merged: list[tuple[float, str]] = []
    for t, what in points:
        if merged and t - merged[-1][0] < 0.4:
            merged[-1] = (merged[-1][0], merged[-1][1] + "; " + what)
        else:
            merged.append((t, what))
    if len(merged) > limit:   # spread the ones we keep over the edit
        step = len(merged) / limit
        merged = [merged[int(i * step)] for i in range(limit)]
    return merged


@dataclass(frozen=True)
class EditorSettings:
    enabled: bool = True
    streamers: tuple[str, ...] = ()        # empty: every streamer
    weekly_budget_usd: float = 10.0
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    per_run: int = 2
    every_s: float = 600.0
    self_check: bool = True
    owner_notes: int = 15

    @classmethod
    def from_config(cls, cfg) -> "EditorSettings":
        g = lambda k, d: cfg.get(f"editor.{k}", d)   # noqa: E731
        return cls(enabled=g("enabled", True) is True, streamers=tuple(g("streamers", []) or ()),
                   weekly_budget_usd=float(g("weekly_budget_usd", 10)), model=str(g("model", cls.model)),
                   effort=str(g("effort", cls.effort)), per_run=int(g("per_run", 2)),
                   every_s=float(g("every_minutes", 10)) * 60, self_check=g("self_check", True) is True,
                   owner_notes=int(g("owner_notes", 15)))


@dataclass
class EditResult:
    edit_id: int
    state: str
    path: str = ""
    cost_usd: float = 0.0
    error: str = ""
    notes: list[str] = field(default_factory=list)


class Editor:
    def __init__(self, *, conn: sqlite3.Connection, client, ffmpeg: Path, writer: PlanWriter, edits_dir: Path,
                 settings: EditorSettings, clock: Callable[[], float] = time.time,
                 sounds: SoundLibrary | None = None):
        self.sounds = sounds
        self.conn = conn
        self.client = client
        self.ffmpeg = ffmpeg
        self.writer = writer
        self.edits_dir = edits_dir
        self.settings = settings
        self.clock = clock

    # -- the budget --------------------------------------------------------------------
    def spent(self) -> float:
        return spent_this_week(self.conn, now=self.clock())

    def can_afford(self) -> bool:
        return self.spent() + EDIT_ESTIMATE_USD <= self.settings.weekly_budget_usd

    def _paid(self, answer: Answer, purpose: str, clip_id: int) -> float:
        return record_usage(self.conn, model=answer.model, purpose=purpose, clip_id=clip_id,
                            input_tokens=answer.input_tokens, output_tokens=answer.output_tokens, now=self.clock())

    # -- which clips -------------------------------------------------------------------
    def busy(self, clip_id: int) -> bool:
        return self.conn.execute("SELECT 1 FROM edits WHERE ck_clip_id = ? AND state = 'working' AND updated_at > ?",
                                 (clip_id, self.clock() - STALE_WORK_S)).fetchone() is not None

    def waiting(self) -> list[int]:
        """Clips waiting for review that have never been edited, newest first. An edit that failed only
        because the Anthropic account had no credit doesn't count: the clip is tried again later."""
        names = self.settings.streamers
        where = f" AND c.streamer IN ({','.join('?' * len(names))})" if names else ""
        rows = self.conn.execute(
            "SELECT c.ck_clip_id FROM clips c WHERE c.status IN ('pending_review', 'spoiler_hold')"
            f"{where} AND NOT EXISTS (SELECT 1 FROM edits e WHERE e.ck_clip_id = c.ck_clip_id "
            "AND NOT (e.state = 'failed' AND e.error LIKE ?)) "
            "ORDER BY c.created_at DESC", [*names, f"%{NO_CREDIT}%"]).fetchall()
        return [int(r[0]) for r in rows]

    def interrupted(self) -> list[int]:
        """Marks edits left 'working' by a stopped watcher or a restarted PC as failed (an upload waits on a
        working edit), and returns the clips to edit again: still in review or approved, and not
        interrupted before (so a clip that keeps breaking the editor isn't retried for ever)."""
        stale = self.conn.execute("SELECT id, ck_clip_id FROM edits WHERE state = 'working' AND updated_at <= ?",
                                  (self.clock() - STALE_WORK_S,)).fetchall()
        again = []
        for row in stale:
            clip_id = int(row["ck_clip_id"])
            before = self.conn.execute("SELECT 1 FROM edits WHERE ck_clip_id = ? AND error = ?",
                                       (clip_id, INTERRUPTED)).fetchone()
            self._finish(int(row["id"]), state="failed", error=INTERRUPTED)
            status = self.conn.execute("SELECT status FROM clips WHERE ck_clip_id = ?", (clip_id,)).fetchone()
            if before is None and status is not None and status[0] in ("pending_review", "spoiler_hold",
                                                                       "approved"):
                again.append(clip_id)
            log.warning("Clip %s's edit %s was interrupted%s", clip_id, row["id"],
                        "; editing it again" if clip_id in again else "")
        return again

    def run_once(self) -> list[EditResult]:
        if not self.settings.enabled:
            return []
        done = []
        for clip_id in (self.interrupted() + self.waiting())[: self.settings.per_run]:
            if not self.can_afford():
                log.info("The editor has spent $%.2f of its $%.2f this week; no more edits until some of it "
                         "is 7 days old.", self.spent(), self.settings.weekly_budget_usd)
                break
            done.append(self.edit(clip_id))
            if done[-1].state == "failed" and out_of_credit(done[-1].error):
                log.warning("The Anthropic account is out of credit: the editor waits for the next round "
                            "(clip %s will be tried again).", clip_id)
                break
        return done

    # -- one edit ----------------------------------------------------------------------
    def _feedback(self) -> list[str]:
        rows = self.conn.execute("SELECT text FROM editor_feedback ORDER BY id DESC LIMIT ?",
                                 (self.settings.owner_notes,)).fetchall()
        return [r[0] for r in rows]

    def brief(self, clip_id: int, source: Path, request: str = "") -> EditBrief:
        row = self.conn.execute("SELECT * FROM clips WHERE ck_clip_id = ?", (clip_id,)).fetchone()
        if row is None:
            raise EditorError(f"We don't track clip {clip_id}.")
        theirs = next((c for c in self.client.video_clips(row["ck_video_id"]) if int(c["id"]) == clip_id), None)
        if theirs is None:
            raise EditorError(f"Clips Kitty doesn't have clip {clip_id} any more.")
        duration = float(theirs["end_s"]) - float(theirs["start_s"])
        if not source.is_file():
            source.parent.mkdir(parents=True, exist_ok=True)
            self.client.download_media(clip_id, source)
        places = ((theirs.get("render_opts") or {}).get("gaming") or {}).get("places") or {}
        lines = self.client.captions(clip_id)
        notes = json.loads(row["notes"] or "[]")
        loud = measure_moments(self.ffmpeg, source)
        from ..insights import brief_notes, trend_notes
        lessons, experiment, exp_name, arm = brief_notes(self.conn, clip_id)
        trends = trend_notes(self.conn)[0]
        win = self.conn.execute("SELECT game FROM windows WHERE id = ?", (row["window_id"],)).fetchone()
        game = win["game"] if win and win["game"] else "GTA 6"   # windows.game: '' = GTA 6
        chat = self._chat(row)
        moments = beatlib.find_moments(loud, beatlib.motion_moments(beatlib.motion_series(self.ffmpeg, source)),
                                       beatlib.chat_moments([t for t, _ in chat], duration), duration)
        overview = beatlib.overview_sheets(frames_at(self.ffmpeg, source, beatlib.overview_times(duration),
                                                     width=beatlib.OVERVIEW_TILE_W))
        bursts = [(m, beatlib.contact_sheet(frames_at(self.ffmpeg, source, beatlib.burst_times(m.at, duration),
                                                      width=beatlib.BURST_TILE_W), 4, beatlib.BURST_TILE_W,
                                            mark=round(m.at, 2)))
                  for m in moments]
        return EditBrief(clip_id=clip_id, streamer=row["streamer"], title=row["title"], duration_s=duration,
                         frames=[], overview=overview, bursts=bursts, chat=chat, cam_box=places.get("cam"),
                         transcript=[(float(x.get("start") or 0), float(x.get("end") or 0), str(x.get("text") or ""))
                                     for x in lines],
                         loud=loud, context="\n".join(notes[:8]),
                         owner_notes=self._feedback(), request=request,
                         sounds=self.sounds.describe() if self.sounds else "",
                         sfx_ids=tuple(self.sounds.ids("sfx")) if self.sounds else (),
                         music_ids=tuple(self.sounds.ids("music")) if self.sounds else (),
                         playbook=lessons, experiment=experiment, experiment_name=exp_name, arm=arm,
                         trends=trends if game == "GTA 6" else [], game=game)

    def _chat(self, row: sqlite3.Row) -> list[tuple[float, str]]:
        """The live chat during the clip, as (clip seconds, message), moved back by the chat's lag."""
        from ..exact import CHAT_LAG_S

        w = self.conn.execute("SELECT start_utc, stream_id FROM windows WHERE id = ?",
                              (row["window_id"],)).fetchone() if "window_id" in row.keys() else None
        if w is None or w["start_utc"] is None:
            return []
        t0 = float(w["start_utc"]) + float(row["start_s"] or 0)
        end = float(row["end_s"] or 0) - float(row["start_s"] or 0)
        rows = self.conn.execute("SELECT t_utc, text FROM chat_messages WHERE stream_id = ? AND t_utc BETWEEN ? "
                                 "AND ? ORDER BY t_utc", (w["stream_id"], t0, t0 + end + CHAT_LAG_S)).fetchall()
        return [(round(float(r[0]) - t0 - CHAT_LAG_S, 1), str(r[1])) for r in rows
                if 0 <= float(r[0]) - t0 - CHAT_LAG_S <= end]

    def _start(self, clip_id: int, request: str) -> int:
        now = self.clock()
        cur = self.conn.execute("INSERT INTO edits (ck_clip_id, state, request, created_at, updated_at) "
                                "VALUES (?, 'working', ?, ?, ?)", (clip_id, request, now, now))
        self.conn.commit()
        return int(cur.lastrowid)

    def _finish(self, edit_id: int, **cols) -> None:
        cols["updated_at"] = self.clock()
        sets = ", ".join(f"{k} = ?" for k in cols)
        self.conn.execute(f"UPDATE edits SET {sets} WHERE id = ?", (*cols.values(), edit_id))
        self.conn.commit()

    def _plan(self, brief: EditBrief, clip_id: int) -> tuple[dict, EditPlan | None, float, dict, list]:
        """(plan JSON, plan, cost, the whole answer, beats). The plan is None when Claude leaves the
        clip as it is. An answer without a beat sheet (a bare plan) isn't held to beats."""
        cost, problem = 0.0, ""
        for _ in range(2):
            answer = self.writer.plan(brief, problem)
            cost += self._paid(answer, "edit plan", clip_id)
            if answer.error:
                problem = answer.error
                continue
            whole = answer.data
            data = whole.get("plan") if isinstance(whole.get("plan"), dict) else whole
            beats = beatlib.parse_beats(whole, brief.duration_s) if "beats" in whole else None
            if whole.get("verdict") == "leave":
                return data, None, cost, whole, beats or []
            try:
                plan = parse_plan(data, brief.duration_s, self.sounds)
            except PlanError as exc:
                problem = str(exc)
                continue
            off = beatlib.anchor_problems(plan, beats) if beats is not None else []
            if off:
                problem = "every move must sit on a beat from your beat sheet: " + "; ".join(off[:6])
                continue
            return data, plan, cost, whole, beats or []
        raise EditorError(f"Claude's plan was refused twice: {problem}")

    def _sound_notes(self, plan: EditPlan, brief: EditBrief) -> list[str]:
        """What's heard, for the owner, and the credit line a music track's licence asks for."""
        if self.sounds is None:
            return []
        shots = build_shots(plan, brief.duration_s, brief.cam_box)
        out = []
        events = sound_events(plan, shots, self.sounds)
        if events:
            out.append("Sounds: " + ", ".join(f"{snd.id} at {t:.1f} s" for t, snd, _ in events))
        track = self.sounds.get(plan.music.track) if plan.music else None
        if track is not None:
            out.append(f"Music: {track.id} ({track.description})")
            if track.credit:
                out.append(MUSIC_CREDIT + track.credit)
        return out

    def edit(self, clip_id: int, request: str = "") -> EditResult:
        """Plans, renders and checks one edit of `clip_id`. Never raises for an ordinary failure:
        the edit row says what went wrong."""
        if self.busy(clip_id):
            return EditResult(0, "busy", error="This clip is already being edited.")
        edit_id = self._start(clip_id, request)
        cost, notes = 0.0, []
        try:
            source = self.edits_dir / f"clip{clip_id}_source.mp4"
            brief = self.brief(clip_id, source, request)
            if brief.experiment_name:
                self._finish(edit_id, experiment=brief.experiment_name, arm=brief.arm)
            data, plan, cost, whole, beats = self._plan(brief, clip_id)
            told = beatlib.beat_notes(whole, beats)
            if plan is None:
                notes = [f"Claude left this clip as it is: {str(whole.get('why') or '')[:300]}"] + told
                self._finish(edit_id, state="unedited", plan=json.dumps(whole), notes=json.dumps(notes), cost_usd=cost)
                log.info("Claude left clip %s as it is (edit %s, $%.2f)", clip_id, edit_id, cost)
                return EditResult(edit_id, "unedited", cost_usd=cost, notes=notes)
            dest = self.edits_dir / f"clip{clip_id}_e{edit_id}.mp4"
            render(self.ffmpeg, source, plan, dest, duration_s=brief.duration_s, cam_box=brief.cam_box,
                   sounds=self.sounds)
            notes = list(plan.notes)
            if self.settings.self_check:
                points = check_points(plan, brief.duration_s, brief.cam_box)
                shots = frames_at(self.ffmpeg, dest, [t for t, _ in points])
                frames = [(t, what, jpeg) for (t, what), (_, jpeg) in zip(points, shots)]
                try:
                    answer = self.writer.check(brief, data, frames)
                except EditorError as exc:      # the first render stands
                    answer = None
                    notes.append(f"The self-check couldn't run ({exc}); this is the first version, unchecked.")
                if answer is not None:
                    cost += self._paid(answer, "edit check", clip_id)
                    problems = [str(p) for p in answer.data.get("problems") or []]
                    fix = fixed_plan(answer.data) if not answer.data.get("ok") else None
                    if fix:
                        trial = dest.with_name(dest.stem + "_fix.mp4")
                        try:
                            fixed = parse_plan(fix, brief.duration_s, self.sounds)
                            off = beatlib.anchor_problems(fixed, beats) if "beats" in whole else []
                            if off:
                                raise PlanError("the fix moved moves off their beats: " + "; ".join(off[:3]))
                            render(self.ffmpeg, source, fixed, trial, duration_s=brief.duration_s,
                                   cam_box=brief.cam_box, sounds=self.sounds)
                            trial.replace(dest)
                            data, plan = fix, fixed
                            notes = list(fixed.notes) + [f"Self-check of the render: {p}" for p in problems]
                        except (PlanError, RenderError) as exc:
                            trial.unlink(missing_ok=True)
                            notes.append(f"The self-check wanted a fix that didn't work ({exc}); this is the first "
                                         "version.")
                    elif problems:
                        notes += [f"Self-check: {p}" for p in problems]
            notes = told + notes + self._sound_notes(plan, brief)
            seconds = sum(s.seconds for s in build_shots(plan, brief.duration_s, brief.cam_box))
            dest.with_suffix(".plan.json").write_text(json.dumps(dict(whole, plan=data) if "beats" in whole else data,
                                                              indent=2), encoding="utf-8")
            self.conn.execute("UPDATE edits SET state = 'replaced', updated_at = ? WHERE ck_clip_id = ? AND "
                              "state = 'ready' AND id != ?", (self.clock(), clip_id, edit_id))
            self._finish(edit_id, state="ready", path=str(dest), plan=json.dumps(data), notes=json.dumps(notes),
                         cost_usd=cost, seconds=round(seconds, 1))
            log.info("Edited clip %s (edit %s, %.1f s, $%.2f)", clip_id, edit_id, seconds, cost)
            return EditResult(edit_id, "ready", str(dest), cost, notes=notes)
        except (EditorError, PlanError, RenderError, OSError) as exc:
            log.warning("Couldn't edit clip %s: %s", clip_id, exc)
            self._finish(edit_id, state="failed", error=str(exc)[:500], cost_usd=cost)
            return EditResult(edit_id, "failed", cost_usd=cost, error=str(exc))
        except Exception as exc:   # Clips Kitty or ffmpeg hiccuped: the row must not stay 'working'
            self._finish(edit_id, state="failed", error=f"{type(exc).__name__}: {exc}"[:500], cost_usd=cost)
            raise


NO_CREDIT = "credit balance is too low"       # the API's 400 when the Anthropic account has run out


def out_of_credit(error: str) -> bool:
    return NO_CREDIT in (error or "")


MUSIC_CREDIT = "The music needs this credit in the description: "


def music_credits(edit_row: sqlite3.Row) -> list[str]:
    """The credit lines the music in an edit asks for (they go into the upload's description)."""
    return [n[len(MUSIC_CREDIT):].strip() for n in json.loads(edit_row["notes"] or "[]")
            if isinstance(n, str) and n.startswith(MUSIC_CREDIT) and n[len(MUSIC_CREDIT):].strip()]


def latest_edit(conn: sqlite3.Connection, clip_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM edits WHERE ck_clip_id = ? AND state != 'replaced' ORDER BY id DESC LIMIT 1",
                        (clip_id,)).fetchone()


class EditorWorker:
    """Runs edits in a background thread, one at a time, each run with its own database connection
    (the review page's and the watcher's connections belong to their own threads)."""

    def __init__(self, make_editor: Callable[[], Editor]):
        self.make_editor = make_editor
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._queue: list[tuple[int, str]] = []

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def request(self, clip_id: int, note: str = "") -> None:
        with self._lock:
            if all(c != clip_id for c, _ in self._queue):
                self._queue.append((clip_id, note))
        self._kick()

    def tick(self) -> None:
        """Edits waiting clips in the background (the watcher calls this every few minutes)."""
        self._kick(auto=True)

    def _kick(self, auto: bool = False) -> None:
        with self._lock:
            if self.running():
                return
            self._thread = threading.Thread(target=self._run, args=(auto,), name="editor", daemon=True)
            self._thread.start()

    def _run(self, auto: bool) -> None:
        editor = None
        try:
            editor = self.make_editor()
            while True:
                with self._lock:
                    job = self._queue.pop(0) if self._queue else None
                    if job is None and not auto:
                        self._thread = None      # a request from now on starts a new thread
                        return
                if job is None:
                    auto = False
                    editor.run_once()
                    continue
                if not editor.can_afford():
                    log.warning("The editor's weekly budget ($%.2f) is used up; clip %s wasn't edited.",
                                editor.settings.weekly_budget_usd, job[0])
                    continue
                editor.edit(*job)
        except Exception:
            log.exception("The editor stopped on a problem")
            with self._lock:
                self._thread = None
        finally:
            if editor is not None:
                editor.conn.close()
