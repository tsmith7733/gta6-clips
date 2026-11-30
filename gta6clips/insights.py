"""Editor step 4: how the Shorts did, and what the editor learns from it.

Once a week (`insights.every_days`):
1. `collect` reads YouTube Analytics (read-only, the `yt-analytics.readonly` scope of the channel's
   sign-in) for every Short we uploaded and keeps the totals in `video_stats`.
2. `clip_facts` puts each Short's numbers next to what we know about it: streamer, length, Claude's
   edit or the original, which edit moves it used, its hook, its time slot, its experiment arm.
3. Claude (`PlaybookWriter`) writes a playbook: a few lessons, each with the Shorts behind it and how
   sure it is, a verdict on last week's experiment, and one experiment for the coming week; and, from
   other channels' GTA 6 Shorts of the week (trends.py, step 5), trend notes, marked weaker.
4. `brief_notes` puts the lessons and, for half the clips (even clip ids: the test arm), the
   experiment into every edit brief.

Nothing here changes anything on YouTube.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Protocol

from . import db, notify
from .publish.schedule import parse_rfc3339

log = logging.getLogger(__name__)

REPORTS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
METRICS = ("views", "engagedViews", "averageViewDuration", "averageViewPercentage", "likes", "comments", "shares",
           "subscribersGained")
COLUMNS = {"views": "views", "engagedViews": "engaged_views", "averageViewDuration": "avg_view_s",
           "averageViewPercentage": "avg_view_pct", "likes": "likes", "comments": "comments", "shares": "shares",
           "subscribersGained": "subscribers"}
IDS_PER_REQUEST = 200
UPLOADED = ("uploaded", "locked_private")
CONFIDENCE = ("low", "medium", "high")
VERDICTS = ("adopt", "drop", "continue", "none")


class InsightsError(Exception):
    """The weekly look couldn't run (the message says why)."""


@dataclass(frozen=True)
class InsightsSettings:
    enabled: bool = True
    every_s: float = 7 * 86400
    min_days_live: float = 2
    model: str = "claude-opus-5-5"
    effort: str = "medium"

    @classmethod
    def from_config(cls, cfg) -> "InsightsSettings":
        g = lambda k, d: cfg.get(f"insights.{k}", d)   # noqa: E731
        return cls(enabled=g("enabled", True) is True, every_s=float(g("every_days", 7)) * 86400,
                   min_days_live=float(g("min_days_live", 2)), model=str(g("model", cls.model)),
                   effort=str(g("effort", cls.effort)))


# -- 1. reading YouTube Analytics ----------------------------------------------------------

class AnalyticsReader:
    """One channel's YouTube Analytics, through its DirectUploader's sign-in."""

    def __init__(self, uploader):
        self.uploader = uploader
        self.metrics = METRICS

    def video_stats(self, ids: list[str], start: date, end: date) -> dict[str, dict]:
        """{youtube_id: {metric: value}} totalled over [start, end] (YouTube's own day boundaries)."""
        out: dict[str, dict] = {}
        for i in range(0, len(ids), IDS_PER_REQUEST):
            out.update(self._report(ids[i:i + IDS_PER_REQUEST], start, end))
        return out

    def _report(self, ids: list[str], start: date, end: date) -> dict[str, dict]:
        from .publish.youtube_direct import YouTubeError

        params = {"ids": "channel==MINE", "startDate": start.isoformat(), "endDate": end.isoformat(),
                  "dimensions": "video", "filters": "video==" + ",".join(ids), "maxResults": str(len(ids))}
        for _ in range(2):
            r = self.uploader.http.get(REPORTS_URL, params=dict(params, metrics=",".join(self.metrics)),
                                       headers={"Authorization": f"Bearer {self.uploader._token()}"})
            if r.status_code == 400 and "engagedViews" in self.metrics and "engagedViews" in r.text:
                self.metrics = tuple(m for m in self.metrics if m != "engagedViews")   # not offered: do without
                continue
            break
        if r.status_code == 403 and ("accessNotConfigured" in r.text or "has not been used" in r.text):
            raise YouTubeError("The YouTube Analytics API is off in your Google Cloud project: APIs & Services → "
                               "Library → YouTube Analytics API → Enable")
        if r.status_code == 403:
            raise YouTubeError(f"{self.uploader.settings.title}'s sign-in can't read analytics: run connect-youtube "
                               f"{self.uploader.settings.key} again ({r.text[:200]})")
        if r.status_code >= 400:
            raise YouTubeError(f"YouTube Analytics refused the report ({r.status_code}): {r.text[:300]}")
        data = r.json()
        names = [h["name"] for h in data.get("columnHeaders") or []]
        return {str(row[0]): dict(zip(names[1:], row[1:])) for row in data.get("rows") or []}


def _uploaded(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The latest upload of each clip that went up (and has its YouTube id)."""
    return conn.execute(
        "SELECT p.* FROM publish_log p WHERE p.state IN ('uploaded', 'locked_private') AND p.youtube_id != '' "
        "AND p.id = (SELECT MAX(q.id) FROM publish_log q WHERE q.ck_clip_id = p.ck_clip_id) "
        "ORDER BY p.publish_at").fetchall()


def collect(conn: sqlite3.Connection, readers: dict[str, AnalyticsReader], *, clipskitty_key: str,
            now: datetime) -> tuple[int, list[str]]:
    """Refreshes video_stats for every uploaded Short that's public by now. Returns (Shorts updated,
    problems). `readers` is keyed by publish.channels key; Clips Kitty's uploads ('' channel) are read
    through `clipskitty_key`'s sign-in, since it's the same channel."""
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in _uploaded(conn):
        if row["publish_at"] and parse_rfc3339(row["publish_at"]) <= now:
            groups.setdefault(row["channel"] or clipskitty_key, []).append(row)
    done, problems = 0, []
    today = now.astimezone(timezone.utc).date()
    for key, rows in groups.items():
        reader = readers.get(key)
        if reader is None:
            problems.append(f"{len(rows)} Short(s) on channel '{key or 'Clips Kitty'}' can't be read: it isn't "
                            "signed in here (connect-youtube)")
            continue
        start = min(parse_rfc3339(r["publish_at"]).astimezone(timezone.utc).date() for r in rows)
        try:
            stats = reader.video_stats([r["youtube_id"] for r in rows], start - timedelta(days=1), today)
        except Exception as exc:   # NotConnected, YouTubeError, network
            problems.append(f"Couldn't read {key}'s analytics: {exc}")
            continue
        for r in rows:
            got = stats.get(r["youtube_id"], {})    # no row yet: YouTube hasn't counted anything
            values = {col: got.get(metric) for metric, col in COLUMNS.items()}
            for col in ("views", "likes", "comments", "shares", "subscribers"):
                values[col] = int(values[col] or 0)
            conn.execute(
                "INSERT INTO video_stats (youtube_id, ck_clip_id, channel, publish_at, views, engaged_views, "
                "avg_view_s, avg_view_pct, likes, comments, shares, subscribers, through_date, fetched_at) "
                "VALUES (:yt, :clip, :channel, :at, :views, :engaged_views, :avg_view_s, :avg_view_pct, :likes, "
                ":comments, :shares, :subscribers, :through, :fetched) ON CONFLICT(youtube_id) DO UPDATE SET "
                "views = excluded.views, engaged_views = excluded.engaged_views, avg_view_s = excluded.avg_view_s, "
                "avg_view_pct = excluded.avg_view_pct, likes = excluded.likes, comments = excluded.comments, "
                "shares = excluded.shares, subscribers = excluded.subscribers, through_date = excluded.through_date, "
                "fetched_at = excluded.fetched_at",
                dict(values, yt=r["youtube_id"], clip=r["ck_clip_id"], channel=r["channel"], at=r["publish_at"],
                     through=today.isoformat(), fetched=time.time()))
            done += 1
        conn.commit()
    return done, problems


def stats_for(conn: sqlite3.Connection, clip_id: int) -> dict | None:
    """The review card's numbers for a published clip, or None before the first look."""
    row = conn.execute("SELECT * FROM video_stats WHERE ck_clip_id = ? ORDER BY fetched_at DESC LIMIT 1",
                       (clip_id,)).fetchone()
    if row is None:
        return None
    d = {k: row[k] for k in row.keys() if k not in ("ck_clip_id", "channel")}
    d["kept_pct"] = _pct(row["engaged_views"], row["views"])
    return d


def _pct(part, whole) -> float | None:
    return round(100.0 * part / whole, 1) if part is not None and whole else None


# -- 2. what we know about each Short ------------------------------------------------------

def summarize_plan(plan: dict) -> dict:
    """The moves an edit used, small enough for the prompt: counts of each list, the hook, the grade."""
    out: dict = {}
    for key, value in plan.items():
        if key in ("notes", "keep"):
            continue
        if isinstance(value, list) and value:
            out[key] = len(value)
            styles = sorted({str(v.get("style")) for v in value if isinstance(v, dict) and v.get("style")})
            if styles:
                out[key + "_styles"] = styles
        elif key == "hook" and isinstance(value, dict) and value.get("text"):
            out["hook"] = str(value["text"])[:80]
            if value.get("style"):
                out["hook_style"] = value["style"]
        elif key == "music" and isinstance(value, dict) and value.get("track"):
            out["music"] = str(value["track"])
        elif isinstance(value, str) and value and value != "none":
            out[key] = value[:40]
    return out


def clip_facts(conn: sqlite3.Connection, *, now: datetime, tz, min_days_live: float) -> list[dict]:
    """One row per uploaded Short with numbers: what it was and how it did. Shorts public for less
    than `min_days_live` are marked `young` (their numbers are still coming in)."""
    out = []
    for p in _uploaded(conn):
        st = conn.execute("SELECT * FROM video_stats WHERE youtube_id = ?", (p["youtube_id"],)).fetchone()
        if st is None:
            continue
        clip = db.get_clip(conn, p["ck_clip_id"])
        edit = conn.execute("SELECT * FROM edits WHERE id = ?", (p["edit_id"],)).fetchone() if p["edit_id"] else None
        when = parse_rfc3339(p["publish_at"])
        days = (now - when).total_seconds() / 86400
        local = when.astimezone(tz)
        length = (edit["seconds"] if edit is not None and edit["seconds"] else
                  (float(clip["end_s"] or 0) - float(clip["start_s"] or 0)) if clip is not None else None)
        fact = {
            "clip": p["ck_clip_id"], "streamer": clip["streamer"] if clip is not None else "", "title": p["title"],
            "version": "Claude's edit" if edit is not None else "original",
            "seconds": round(length, 1) if length else None,
            "posted": local.strftime("%a %H:%M"), "days_live": round(days, 1),
            "views": st["views"], "kept_watching_pct": _pct(st["engaged_views"], st["views"]),
            "avg_view_s": st["avg_view_s"], "avg_view_pct": st["avg_view_pct"], "likes": st["likes"],
            "comments": st["comments"], "shares": st["shares"], "subscribers": st["subscribers"],
        }
        if edit is not None:
            try:
                fact["edit"] = summarize_plan(json.loads(edit["plan"] or "{}"))
            except ValueError:
                fact["edit"] = {}
            if edit["experiment"]:
                fact["experiment"], fact["arm"] = edit["experiment"], edit["arm"]
        if days < min_days_live:
            fact["young"] = True
        out.append(fact)
    return out


# -- 3. the playbook -----------------------------------------------------------------------

PLAYBOOK_PROMPT = """\
You coach the editor of a YouTube Shorts channel that posts clips of streamers playing GTA 6. Another
Claude edits each clip (zooms, replays, freezes, captions, a hook line, sound effects, music) and the
channel owner approves it; sometimes the owner uploads Clips Kitty's unedited original instead.

You get every Short that is public, with what it was (streamer, length, edited or original, the edit's
moves and hook, its time slot) and its YouTube numbers so far:
- views: how often it started playing in the Shorts feed.
- kept_watching_pct: the share of those views that kept watching instead of swiping away (YouTube's
  engaged views). The most important number for Shorts: the feed shows a Short to more people when
  fewer swipe it away.
- avg_view_pct: average % of the Short watched (over 100 means people rewatched).
- likes, comments, shares, subscribers gained.
Shorts marked young have been public under two days: their numbers are still coming in, so don't
draw lessons from them alone.

What the editor controls, and so all a lesson or an experiment may ask of it: how one clip is cut
(where it starts and ends, so its length), the hook line, captions, zooms, replays, freezes, speed,
effects, stickers, sound effects and music. It doesn't pick which clips are made, make compilations,
choose the title or the posting time, or decide whether the edit or the original is uploaded: put
observations about those in the summary, as notes for the owner.

Write the playbook:
- summary: two or three plain sentences on how the channel is doing and what stands out.
- lessons: at most 6 things the editor should do or avoid, each one an instruction it can follow on
  the next clip ("Open on the crash itself; hooks that describe the setup were swiped more"), with
  the clip ids behind it in evidence and how sure you are. Be honest about small numbers: with a
  handful of views a difference is noise, so say low or leave the lesson out. Never invent a lesson
  the numbers don't show. Keep the owner's taste in mind: few, purposeful edits tied to what happens.
- previous_experiment: if an experiment ran (clips carry experiment and arm: test clips were told to
  try it, control clips weren't), compare the arms and decide: adopt (it worked: also make it a
  lesson), drop (it didn't), continue (too few Shorts yet to tell), or none (no experiment ran).
- experiment: one change to try next week, as an instruction to the editor (change), the number that
  will judge it (measure) and why it's worth testing. The editor gets it on half the clips (the test
  group) and edits the other half as usual (the control group), so phrase it as what to do
  differently in an edit. Pick something the numbers hint at but can't prove yet. Use an empty name
  when nothing is worth testing.
- trends: if other channels' GTA 6 Shorts from the past week are given (trend_videos), what they
  show. Their views depend on the channel's size and luck, and you only see title, length, posting
  time, views, likes and comments: not their retention, not how they're edited. So these are weaker
  than the channel's own numbers and never overrule a lesson. Cite video ids in evidence. Learn
  mostly from Shorts like this channel's (clips of a streamer's GTA 6 stream, often found by a
  streamer's name); skits, reactions and news Shorts are a different format, so only note them.
  - summary: one or two sentences on what's drawing views this week.
  - edit_notes: at most 4 things the editor can act on in one clip, only what titles and lengths
    support (length, what to open on, the kind of moment to make the hook about, hook wording).
    Never claim how their videos are edited.
  - title_notes: at most 4 patterns in the strongest titles, for the owner's titles and the
    compilation title writer. Never suggest copying a title.
  - moments: at most 4 kinds of moments drawing views (police chases, glitches, NPC reactions...),
    for the owner to know about.
  Empty lists when nothing stands out; empty everything when no trend_videos are given.
"""


def playbook_schema() -> dict:
    s = {"type": "string"}
    lesson = {"type": "object", "properties": {
        "text": s, "confidence": {"type": "string", "enum": list(CONFIDENCE)},
        "evidence": {"type": "array", "items": {"type": "integer"}}},
        "required": ["text", "confidence", "evidence"], "additionalProperties": False}
    previous = {"type": "object", "properties": {"verdict": {"type": "string", "enum": list(VERDICTS)}, "why": s},
                "required": ["verdict", "why"], "additionalProperties": False}
    experiment = {"type": "object", "properties": {"name": s, "change": s, "measure": s, "why": s},
                  "required": ["name", "change", "measure", "why"], "additionalProperties": False}
    note = {"type": "object", "properties": {"text": s, "evidence": {"type": "array", "items": s}},
            "required": ["text", "evidence"], "additionalProperties": False}
    notes = {"type": "array", "items": note}
    trends = {"type": "object", "properties": {"summary": s, "edit_notes": notes, "title_notes": notes,
                                               "moments": notes},
              "required": ["summary", "edit_notes", "title_notes", "moments"], "additionalProperties": False}
    return {"type": "object", "properties": {
        "summary": s, "lessons": {"type": "array", "items": lesson}, "previous_experiment": previous,
        "experiment": experiment, "trends": trends},
        "required": ["summary", "lessons", "previous_experiment", "experiment", "trends"],
        "additionalProperties": False}


class PlaybookWriter(Protocol):
    def write(self, facts: list[dict], previous: dict | None, trends: list[dict] | None = None):
        ...   # -> editing.editor.Answer


class ClaudePlaybookWriter:
    """PlaybookWriter backed by the Claude API, through the editor's caller (same errors, same pricing)."""

    def __init__(self, model: str = "claude-opus-5-5", effort: str = "medium", client=None):
        from .editing.editor import ClaudePlanWriter

        self._caller = ClaudePlanWriter(model=model, effort=effort, client=client)

    def write(self, facts: list[dict], previous: dict | None, trends: list[dict] | None = None):
        from .trends import for_prompt

        text = "The Shorts (oldest first):\n" + "\n".join(json.dumps(f, ensure_ascii=False) for f in facts)
        if previous:
            previous = {k: v for k, v in previous.items() if k != "trends"}
            text += "\n\nLast week's playbook:\n" + json.dumps(previous, ensure_ascii=False)
        if trends:
            text += ("\n\ntrend_videos: other channels' GTA 6 Shorts of the past week, fastest-growing first:\n" +
                     "\n".join(json.dumps(v, ensure_ascii=False) for v in for_prompt(trends)))
        else:
            text += "\n\nNo trend_videos this week."
        return self._caller._ask(PLAYBOOK_PROMPT, [{"type": "text", "text": text}], playbook_schema())


def parse_trends(data: dict, videos: list[dict]) -> dict:
    """The trends part of an answer: notes cite real trend videos (or are dropped), at most 4 each."""
    from .trends import cited

    known = {v["id"] for v in videos}
    out: dict = {"summary": str(data.get("summary") or "").strip()[:600] if known else ""}
    used: set[str] = set()
    for key in ("edit_notes", "title_notes", "moments"):
        notes = []
        for item in (data.get(key) or []) if known else []:
            text = str((item or {}).get("text") or "").strip()
            evidence = [str(e) for e in (item or {}).get("evidence") or [] if str(e) in known]
            if text and evidence:
                notes.append({"text": text[:300], "evidence": evidence[:6]})
        out[key] = notes[:4]
        for n in out[key]:
            used.update(n["evidence"])
    out["videos"] = len(videos)
    out["trend_videos"] = cited(videos, used)
    return out


def parse_playbook(data: dict, facts: list[dict], previous: dict | None, trends: list[dict] | None = None) -> dict:
    """Keeps the parts of Claude's answer that hold up: lessons cite real Shorts; a continued
    experiment stays exactly the one that was running."""
    known = {f["clip"] for f in facts}
    lessons = []
    for item in data.get("lessons") or []:
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        evidence = [int(c) for c in item.get("evidence") or [] if isinstance(c, int) and c in known]
        conf = item.get("confidence") if item.get("confidence") in CONFIDENCE else "low"
        lessons.append({"text": text[:400], "confidence": conf, "evidence": evidence})
    prev = data.get("previous_experiment") or {}
    verdict = prev.get("verdict") if prev.get("verdict") in VERDICTS else "none"
    running = (previous or {}).get("experiment") or {}
    if not running.get("name"):
        verdict = "none"
    exp = data.get("experiment") or {}
    experiment = {k: str(exp.get(k) or "").strip()[:400] for k in ("name", "change", "measure", "why")}
    if verdict == "continue":
        experiment = dict(running)
    if not experiment["name"] or not experiment["change"]:
        experiment = {"name": "", "change": "", "measure": "", "why": ""}
    return {"summary": str(data.get("summary") or "").strip()[:1500], "lessons": lessons[:6],
            "previous_experiment": {"name": running.get("name", ""), "verdict": verdict,
                                    "why": str(prev.get("why") or "").strip()[:600]},
            "experiment": experiment,
            "trends": parse_trends(data.get("trends") or {}, trends or [])}


def latest_playbook(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM playbooks ORDER BY id DESC LIMIT 1").fetchone()


def current_playbook(conn: sqlite3.Connection) -> dict | None:
    row = latest_playbook(conn)
    if row is None:
        return None
    return dict(json.loads(row["data"]), id=row["id"], created_at=row["created_at"], videos=row["videos"],
                cost_usd=row["cost_usd"])


def arm_for(clip_id: int) -> str:
    return "test" if clip_id % 2 == 0 else "control"


def brief_notes(conn: sqlite3.Connection, clip_id: int) -> tuple[list[str], str, str, str]:
    """(lessons for the brief, the experiment instruction for this clip or '', experiment name, arm)."""
    book = current_playbook(conn)
    if book is None:
        return [], "", "", ""
    lessons = [f"{x['text']} (confidence: {x['confidence']})" for x in book.get("lessons") or []]
    exp = book.get("experiment") or {}
    if not exp.get("name"):
        return lessons, "", "", ""
    arm = arm_for(clip_id)
    return lessons, (exp["change"] if arm == "test" else ""), exp["name"], arm


def trend_notes(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """(this week's trend notes for edit briefs, trend notes for titles); empty without trends."""
    book = current_playbook(conn)
    t = (book or {}).get("trends") or {}
    return [x["text"] for x in t.get("edit_notes") or []], [x["text"] for x in t.get("title_notes") or []]


# -- the weekly run ------------------------------------------------------------------------

class Insights:
    def __init__(self, *, conn: sqlite3.Connection, readers: dict[str, AnalyticsReader], clipskitty_key: str,
                 writer: PlaybookWriter | None, settings: InsightsSettings, tz,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 clock: Callable[[], float] = time.time,
                 trends: Callable[[sqlite3.Connection, datetime], tuple[list[dict], list[str]]] | None = None):
        self.conn = conn
        self.trends = trends
        self.readers = readers
        self.clipskitty_key = clipskitty_key
        self.writer = writer
        self.settings = settings
        self.tz = tz
        self.now = now
        self.clock = clock

    def due(self) -> bool:
        row = latest_playbook(self.conn)
        return self.settings.enabled and (row is None or self.clock() - float(row["created_at"]) >=
                                          self.settings.every_s)

    def refresh_stats(self) -> tuple[int, list[str]]:
        return collect(self.conn, self.readers, clipskitty_key=self.clipskitty_key, now=self.now())

    def run(self) -> dict:
        """Reads the numbers, writes and keeps a playbook, tells Discord. Returns the playbook."""
        from .editing.editor import record_usage

        updated, problems = self.refresh_stats()
        for p in problems:
            log.warning("Insights: %s", p)
        facts = clip_facts(self.conn, now=self.now(), tz=self.tz, min_days_live=self.settings.min_days_live)
        if not facts:
            raise InsightsError("No uploaded Short has numbers yet" + (f" ({problems[0]})" if problems else ""))
        if self.writer is None:
            raise InsightsError("The playbook needs ANTHROPIC_API_KEY in .env")
        previous = current_playbook(self.conn)
        videos: list[dict] = []
        if self.trends is not None:
            try:
                videos, tproblems = self.trends(self.conn, self.now())
            except Exception as exc:     # the trends are extra: the playbook goes ahead without them
                videos, tproblems = [], [f"Trends: {exc}"]
            for p in tproblems:
                log.warning("Insights: %s", p)
        answer = self.writer.write(facts, previous, videos)
        cost = record_usage(self.conn, model=answer.model, purpose="edit playbook", clip_id=None,
                            input_tokens=answer.input_tokens, output_tokens=answer.output_tokens, now=self.clock())
        book = parse_playbook(answer.data, facts, previous, videos)
        cur = self.conn.execute("INSERT INTO playbooks (created_at, data, videos, model, cost_usd) VALUES (?, ?, ?, ?, ?)",
                                (self.clock(), json.dumps(book), len(facts), answer.model, cost))
        self.conn.commit()
        log.info("Playbook %s written from %d Shorts (%d numbers refreshed, $%.3f)", cur.lastrowid, len(facts),
                 updated, cost)
        notify.current().insights(discord_summary(book, facts))
        return dict(book, id=cur.lastrowid, videos=len(facts), cost_usd=cost)


def discord_summary(book: dict, facts: list[dict]) -> str:
    views = sum(f["views"] or 0 for f in facts)
    lines = [f"📊 **Weekly look at the Shorts** ({len(facts)} Shorts, {views} views in all)", book["summary"]]
    for x in book["lessons"][:4]:
        lines.append(f"• {x['text']} ({x['confidence']})")
    prev = book["previous_experiment"]
    if prev["verdict"] != "none":
        lines.append(f"Last experiment, {prev['name']}: **{prev['verdict']}**. {prev['why']}")
    if book["experiment"]["name"]:
        lines.append(f"Trying next on half the clips: **{book['experiment']['name']}**. {book['experiment']['change']}")
    t = book.get("trends") or {}
    if t.get("summary"):
        lines.append(f"📈 Trending in GTA 6 Shorts ({t['videos']} looked at): {t['summary']}")
        lines += [f"• Moment: {x['text']}" for x in t.get("moments") or []][:3]
    return "\n".join(lines)[:1900]


class InsightsWorker:
    """Runs the weekly look in a background thread with its own database connection."""

    def __init__(self, make: Callable[[], Insights]):
        self.make = make
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def tick(self) -> None:
        with self._lock:
            if self.running():
                return
            self._thread = threading.Thread(target=self._run, name="insights", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        insights = None
        try:
            insights = self.make()
            if insights.due():
                insights.run()
        except InsightsError as exc:
            log.info("No playbook this time: %s", exc)
        except Exception as exc:
            from .editing.editor import EditorError
            if isinstance(exc, EditorError):     # the Claude API: a key, rate or network problem
                log.warning("The weekly playbook couldn't be written: %s", exc)
            else:
                log.exception("The weekly look at the Shorts stopped on a problem")
        finally:
            if insights is not None:
                insights.conn.close()
