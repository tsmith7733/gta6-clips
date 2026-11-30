"""Finding a clip's moments, showing them to Claude up close, and holding its plan to them.

The editor used to see 12 small frames spread over the clip (one every ~3 s), so it never saw a
crash and placed its zooms, booms and stickers from the transcript and loudness alone: the owner
found the edits random (2026-11-30). Now:

- `find_moments` picks the few moments that matter from free signals: where it gets loud (he yells,
  something bangs), where the picture suddenly changes (a crash, an explosion, a camera snap) and
  where chat spikes (people react a few seconds late; that lag is taken off before this).
- `burst_sheet` shows each one as 8 frames a quarter second apart, so the payoff is seen to the
  second, and `overview_sheets` shows the whole clip every 1.5 s. Both are contact sheets (one
  image of many labelled tiles), which costs far fewer tokens than separate frames.
- Claude writes a beat sheet (setup, payoff, reaction, punchline, dead stretch: what it saw and
  heard, and when) before the plan, may leave a clip as it is, and `anchor_problems` refuses a
  plan whose moves don't sit on a beat (a visual move needs a beat it saw).
"""

from __future__ import annotations

import io
import subprocess
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from ..media import _popen_kwargs
from .moments import LoudMoment
from .plan import EditPlan

BURST_OFFSETS = (-1.25, -1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.5)
BURST_TILE_W = 270                 # 4 x 2 tiles of 270 x 480: a 1080 x 960 sheet
OVERVIEW_STEP_S = 1.5
OVERVIEW_TILE_W = 180              # 6 x 4 tiles of 180 x 320 per sheet: 1080 x 1280
MAX_MOMENTS = 6
MERGE_S = 1.5
MOTION_FPS = 10
BEAT_KINDS = ("setup", "payoff", "reaction", "punchline", "dead")
EVIDENCE = ("seen", "heard", "both")
SLACK_S = 0.5                      # a move may start this far outside its beat


@dataclass(frozen=True)
class Moment:
    at: float                      # clip seconds: the instant to look at
    why: tuple[str, ...]           # "loud (+6 dB)", "sudden picture change", "chat spike (14 messages)"
    score: float


# -- signals ------------------------------------------------------------------------------
def motion_series(ffmpeg: Path, media: Path, fps: int = MOTION_FPS) -> list[float]:
    """How much the picture changes from one frame to the next (mean absolute difference of small
    grey frames, 0-255), at `fps` frames a second."""
    from PIL import Image, ImageChops, ImageStat

    w, h = 108, 192
    proc = subprocess.run([str(ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(media), "-vf",
                           f"fps={fps},scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
                          capture_output=True, **_popen_kwargs())
    data, size = proc.stdout, w * h
    frames = [Image.frombytes("L", (w, h), data[i:i + size]) for i in range(0, len(data) - size + 1, size)]
    out = [0.0]
    for a, b in zip(frames, frames[1:]):
        out.append(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])
    return out


def motion_moments(values: list[float], fps: int = MOTION_FPS, *, ratio: float = 2.5, floor: float = 6.0,
                   top: int = 6) -> list[Moment]:
    """Sudden picture changes: runs well over the clip's usual frame-to-frame change, at their peak."""
    if len(values) < 3:
        return []
    base = max(1.0, median(values))
    out, i = [], 0
    while i < len(values):
        if values[i] < max(floor, base * ratio):
            i += 1
            continue
        j = i
        while j + 1 < len(values) and values[j + 1] >= max(floor, base * ratio):
            j += 1
        k = max(range(i, j + 1), key=lambda n: values[n])
        calm = all(values[n] < base * 1.5 for n in (i - 1, j + 1) if 0 <= n < len(values))
        if not (j == i and calm):      # one frame that changes, then calm again: a cut in the video, not an event
            out.append(Moment(round(k / fps, 2), ("sudden picture change",), values[k] / base))
        i = j + 1
    return sorted(out, key=lambda m: -m.score)[:top]


def chat_moments(times: list[float], duration_s: float, *, bin_s: float = 2.0, top: int = 4) -> list[Moment]:
    """Bursts of chat (already moved back by the chat's lag), at the start of the busiest bin."""
    if not times or duration_s <= 0:
        return []
    bins = [0] * (int(duration_s // bin_s) + 1)
    for t in times:
        if 0 <= t <= duration_s:
            bins[int(t // bin_s)] += 1
    base = max(1.0, median(bins))
    peaks = [(n, i) for i, n in enumerate(bins) if n >= max(4, base * 2.5)]
    return [Moment(round(i * bin_s + bin_s / 2, 2), (f"chat spike ({n} messages)",), n / base)
            for n, i in sorted(peaks, reverse=True)[:top]]


def _precision(m: Moment) -> int:
    """How exactly a signal times its moment: picture changes to a frame, loudness to a quarter
    second, chat only to a couple of seconds."""
    whys = " ".join(m.why)
    return 0 if "picture" in whys else 1 if "loud" in whys else 2


def find_moments(loud: list[LoudMoment], motion: list[Moment], chat: list[Moment], duration_s: float,
                 top: int = MAX_MOMENTS) -> list[Moment]:
    """The few moments worth a close look, in time order. Signals within MERGE_S of each other are
    one moment (a crash is loud and changes the picture), which ranks it higher."""
    cands = [Moment(m.peak, (f"loud (+{m.over_db:.0f} dB)",), m.over_db / 5) for m in loud]
    cands += [Moment(m.at, m.why, min(m.score, 8) / 2) for m in motion]
    cands += [Moment(m.at, m.why, min(m.score, 8) / 2.5) for m in chat]
    merged: list[Moment] = []
    for c in sorted(cands, key=lambda m: -m.score):
        near = next((i for i, m in enumerate(merged) if abs(m.at - c.at) <= MERGE_S), None)
        if near is None:
            merged.append(c)
        else:
            m = merged[near]
            at = c.at if _precision(c) < _precision(m) else m.at    # the time from the most exact signal
            merged[near] = Moment(at, m.why + tuple(w for w in c.why if w not in m.why), m.score + c.score)
    best = sorted(merged, key=lambda m: -m.score)[:top]
    return sorted((Moment(max(0.0, min(duration_s - 0.1, m.at)), m.why, round(m.score, 2)) for m in best),
                  key=lambda m: m.at)


# -- contact sheets -------------------------------------------------------------------------
def _label_font(size: int):
    from PIL import ImageFont

    from .render import find_font

    try:
        return ImageFont.truetype(str(find_font()), size)
    except Exception:   # noqa: BLE001 - a label in the default font is fine
        return ImageFont.load_default()


def contact_sheet(frames: list[tuple[float, bytes]], cols: int, tile_w: int, mark: float | None = None) -> bytes:
    """One JPEG of the frames as labelled tiles (left to right, top to bottom). The tile at `mark`
    gets a yellow border."""
    from PIL import Image, ImageDraw

    tile_h = tile_w * 16 // 9
    rows = max(1, -(-len(frames) // cols))
    sheet = Image.new("RGB", (cols * tile_w, rows * tile_h), (20, 20, 20))
    draw = ImageDraw.Draw(sheet)
    font = _label_font(max(14, tile_w // 9))
    for n, (t, jpeg) in enumerate(frames):
        x, y = (n % cols) * tile_w, (n // cols) * tile_h
        try:
            img = Image.open(io.BytesIO(jpeg)).convert("RGB").resize((tile_w, tile_h))
        except Exception:   # noqa: BLE001 - an unreadable frame stays a dark tile
            continue
        sheet.paste(img, (x, y))
        label = f"{t:.2f} s"
        box = draw.textbbox((x + 4, y + 4), label, font=font)
        draw.rectangle((box[0] - 3, box[1] - 3, box[2] + 3, box[3] + 3), fill=(0, 0, 0))
        draw.text((x + 4, y + 4), label, font=font, fill=(255, 255, 255))
        if mark is not None and abs(t - mark) < 0.01:
            draw.rectangle((x + 1, y + 1, x + tile_w - 2, y + tile_h - 2), outline=(255, 221, 0), width=4)
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=80)
    return out.getvalue()


def burst_times(at: float, duration_s: float) -> list[float]:
    return [round(at + o, 2) for o in BURST_OFFSETS if 0 <= at + o < duration_s]


def overview_times(duration_s: float) -> list[float]:
    n = max(1, int(duration_s // OVERVIEW_STEP_S))
    return [round(OVERVIEW_STEP_S / 2 + i * OVERVIEW_STEP_S, 2) for i in range(n)
            if OVERVIEW_STEP_S / 2 + i * OVERVIEW_STEP_S < duration_s]


def overview_sheets(frames: list[tuple[float, bytes]], per_sheet: int = 24) -> list[bytes]:
    return [contact_sheet(frames[i:i + per_sheet], 6, OVERVIEW_TILE_W) for i in range(0, len(frames), per_sheet)]


# -- the beat sheet -------------------------------------------------------------------------
@dataclass(frozen=True)
class Beat:
    kind: str
    start: float
    end: float
    at: float
    what: str
    evidence: str


def parse_beats(data: dict, duration_s: float) -> list[Beat]:
    out = []
    for b in data.get("beats") or []:
        try:
            start, end = max(0.0, float(b.get("start"))), min(duration_s, float(b.get("end")))
            at = float(b.get("at", start))
        except (TypeError, ValueError):
            continue
        kind, evidence = str(b.get("kind") or ""), str(b.get("evidence") or "heard")
        if kind not in BEAT_KINDS or end <= start:
            continue
        out.append(Beat(kind, start, end, min(max(at, start), end), str(b.get("what") or "")[:200],
                        evidence if evidence in EVIDENCE else "heard"))
    return sorted(out, key=lambda b: b.start)


def _on(beats: list[Beat], a: float, b: float, *, seen: bool = False, kinds=None) -> bool:
    for x in beats:
        if kinds and x.kind not in kinds:
            continue
        if x.kind == "dead" and not kinds:
            continue
        if seen and x.evidence == "heard":
            continue
        if a < x.end + SLACK_S and x.start - SLACK_S < b:
            return True
    return False


def anchor_problems(plan: EditPlan, beats: list[Beat]) -> list[str]:
    """Moves that don't sit on a beat. Visual moves (a game zoom, a replay, a freeze, a flash, a
    sticker, an effect) need a beat that was seen; a punch-in on his face or a text can sit on one
    that was only heard. Speed changes go on dead stretches, not on a payoff or punchline."""
    out = []
    for z in plan.zooms:
        if not _on(beats, z.start, z.end, seen=z.target != "cam"):
            out.append(f"the {z.target} zoom at {z.start:.1f}-{z.end:.1f} s isn't on a beat"
                       + ("" if z.target == "cam" else " you saw"))
    for r in plan.replays:
        if not _on(beats, r.start, r.end, seen=True, kinds=("payoff",)):
            out.append(f"the replay of {r.start:.1f}-{r.end:.1f} s isn't of a payoff you saw")
    for f in plan.freezes:
        if not _on(beats, f.at, f.at + 0.1, seen=True):
            out.append(f"the freeze at {f.at:.1f} s isn't on a beat you saw")
    for t in plan.flashes:
        if not _on(beats, t, t + 0.1, seen=True, kinds=("payoff",)):
            out.append(f"the flash at {t:.1f} s isn't on a payoff you saw")
    for s in plan.stickers:
        if not _on(beats, s.start, s.end, seen=True):
            out.append(f"the {s.kind} sticker at {s.start:.1f} s isn't on a beat you saw")
    for e in plan.effects:
        if not _on(beats, e.start, e.end, seen=True):
            out.append(f"the {e.kind} effect at {e.start:.1f} s isn't on a beat you saw")
    for t in plan.texts:
        if not _on(beats, t.start, t.end):
            out.append(f"the text '{t.text}' at {t.start:.1f} s isn't on a beat")
    for s in plan.sounds:
        if not _on(beats, s.at, s.at + 0.1):
            out.append(f"the sound at {s.at:.1f} s isn't on a beat")
    for s in plan.speeds:
        if _on(beats, s.start + SLACK_S, s.end - SLACK_S, kinds=("payoff", "punchline")) and s.speed > 1:
            out.append(f"the fast-forward at {s.start:.1f}-{s.end:.1f} s runs over a payoff or punchline")
    return out


def beat_notes(data: dict, beats: list[Beat]) -> list[str]:
    """The beat sheet, as lines for the owner."""
    out = []
    if data.get("story"):
        out.append(f"What happens: {str(data['story'])[:300]}")
    for b in beats:
        if b.kind != "dead":
            out.append(f"Beat, {b.kind} at {b.at:.1f} s ({b.evidence}): {b.what}")
    return out
