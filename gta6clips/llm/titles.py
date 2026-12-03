"""Writes 3 title options and an on-screen hook for each clip, with Claude.

All prompts for this pipeline live in this package. The spoiler check joins it
in Phase 2.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Protocol

log = logging.getLogger(__name__)

MAX_TITLE_CHARS = 100   # YouTube's hard limit
MAX_HOOK_CHARS = 60
MAX_DESCRIPTION_CHARS = 600

SYSTEM_PROMPT = """\
You write YouTube Shorts metadata for clips of streamers playing GTA 6 (Grand Theft Auto VI).

For the clip you're given, write:
- titles: exactly 3 different title options. Each under 70 characters, punchy and specific to \
what happens in this clip. Vary the angle: one about the moment itself, one about the streamer's \
reaction, one curiosity-driven. Use the streamer's name in at most one of them.
- hook: one short line (under 40 characters) shown on screen in the first 2 seconds that teases \
the payoff, e.g. "He did NOT expect that 💀". At most one emoji.

Rules:
- Only describe what the transcript and clip details support. Never invent events, quotes or outcomes.
- No story spoilers: don't name story missions, plot twists or how the story ends.
- No hashtags, no quotation marks around the whole title, no ALL-CAPS titles.
"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "titles": {"type": "array", "items": {"type": "string"}},
        "hook": {"type": "string"},
    },
    "required": ["titles", "hook"],
    "additionalProperties": False,
}


class TitleWriterError(Exception):
    """No usable titles came back."""


@dataclass(frozen=True)
class ClipBrief:
    streamer: str
    source_title: str
    clipskitty_title: str
    clipskitty_hook: str
    transcript: str
    duration_s: float
    context: str = ""   # what happens, when we know it (a compilation's list of fails)
    game: str = "GTA 6"  # games.Game.name: the streamer's other games go on the channel too


@dataclass(frozen=True)
class TitleSuggestions:
    titles: list[str]   # exactly 3
    hook: str
    description: str = ""   # only the compilation writer writes one; '' keeps Clips Kitty's


class TitleWriter(Protocol):
    def write(self, brief: ClipBrief) -> TitleSuggestions: ...


def _clean(text: str, limit: int) -> str:
    text = " ".join(str(text).split()).strip().strip('"').strip()
    return text[:limit].rstrip()


def parse_suggestions(raw: str, fallback_title: str) -> TitleSuggestions:
    """Validates Claude's JSON. Pads with Clips Kitty's own title if fewer than 3 came back."""
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise TitleWriterError(f"Claude returned invalid JSON: {raw[:200]!r}") from exc
    titles: list[str] = []
    for t in data.get("titles") or []:
        cleaned = _clean(t, MAX_TITLE_CHARS)
        if cleaned and cleaned.lower() not in {x.lower() for x in titles}:
            titles.append(cleaned)
    fallback = _clean(fallback_title, MAX_TITLE_CHARS)
    if fallback and len(titles) < 3 and fallback.lower() not in {x.lower() for x in titles}:
        titles.append(fallback)
    if not titles:
        raise TitleWriterError("Claude returned no usable titles")
    description = " ".join(str(data.get("description") or "").split())[:MAX_DESCRIPTION_CHARS]
    return TitleSuggestions(titles=titles[:3], hook=_clean(data.get("hook", ""), MAX_HOOK_CHARS),
                            description=description)


def brief_prompt(brief: ClipBrief) -> str:
    return (
        f"Streamer: {brief.streamer}\n"
        f"Stream title: {brief.source_title or '(unknown)'}\n"
        + (f"Game: {brief.game} (not GTA 6: write for this game)\n" if brief.game != "GTA 6" else "")
        + f"Clip length: {brief.duration_s:.0f} seconds\n"
        f"Clips Kitty's draft title: {brief.clipskitty_title or '(none)'}\n"
        f"Line the clip was picked for: {brief.clipskitty_hook or '(none)'}\n\n"
        + (f"What happens in it:\n{brief.context}\n\n" if brief.context else "")
        + f"Transcript of the clip:\n{brief.transcript or '(no speech)'}"
    )


COMPILATION_PROMPT = """You write YouTube Shorts metadata for compilations: several short moments of one streamer playing GTA 6 (Grand Theft Auto VI), joined into one Short. You're given what happens in each moment, in order.

Write:
- titles: exactly 3 different title options, each under 70 characters, punchy and specific. Say it's a compilation of that kind of moment (e.g. "Every Time Peanut Got Behind the Wheel") and name the wildest one where it helps. Use the streamer's name in at most two of them.
- hook: one short line (under 40 characters) shown on screen in the first 2 seconds. At most one emoji.
- description: 1-2 plain sentences about the compilation. No links, no hashtags, no credit line (those are added for you).

Rules:
- Only describe what the moments listed support. Never invent events, quotes or outcomes.
- No story spoilers: don't name story missions, plot twists or how the story ends.
- No quotation marks around the whole title, no ALL-CAPS titles.
"""

COMPILATION_SCHEMA = {
    "type": "object",
    "properties": {
        "titles": {"type": "array", "items": {"type": "string"}},
        "hook": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["titles", "hook", "description"],
    "additionalProperties": False,
}


class ClipsKittyTitles:
    """Free TitleWriter: keeps the title Clips Kitty wrote. No API calls, no hook.

    With a `suffix` such as " | {streamer} GTA 6", the first option names the streamer, the way
    the big streamer-clip channels title theirs (viewers search for the streamer); the plain
    title stays as the second option.
    """

    def __init__(self, suffix: str = "", other_suffix: str = " | {streamer} {game}"):
        self.suffix = suffix
        self.other_suffix = other_suffix

    def write(self, brief: ClipBrief) -> TitleSuggestions:
        title = _clean(brief.clipskitty_title, MAX_TITLE_CHARS) or f"{brief.streamer} {brief.game} moment"
        titles = [title]
        suffix = self.suffix
        if brief.game != "GTA 6":   # " | {streamer} GTA 6" would mislabel another game's clip
            suffix = self.other_suffix
        if suffix:
            branded = title + suffix.format(streamer=brief.streamer, game=brief.game)
            if len(branded) <= MAX_TITLE_CHARS and brief.streamer.lower() not in title.lower():
                titles = [branded, title]
        return TitleSuggestions(titles=titles, hook="")


class ClaudeTitleWriter:
    """TitleWriter backed by the Claude API. Reads ANTHROPIC_API_KEY from the environment."""

    def __init__(self, model: str = "claude-opus-5-5", effort: str = "medium", client=None,
                 system_prompt: str = SYSTEM_PROMPT, schema: dict | None = None):
        self.system_prompt = system_prompt
        self.schema = schema or OUTPUT_SCHEMA
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self._client = client
        self.model = model
        self.effort = effort

    def write(self, brief: ClipBrief) -> TitleSuggestions:
        import anthropic

        try:
            response = self._client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=self.system_prompt,
                messages=[{"role": "user", "content": brief_prompt(brief)}],
                output_config={"effort": self.effort,
                               "format": {"type": "json_schema", "schema": self.schema}},
                # If the model declines, the API retries on a fallback model in the same call.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AuthenticationError as exc:
            raise TitleWriterError("The Claude API key in .env (ANTHROPIC_API_KEY) was rejected") from exc
        except anthropic.RateLimitError as exc:
            raise TitleWriterError("Claude API rate limit reached; try again in a minute") from exc
        except anthropic.APIStatusError as exc:
            raise TitleWriterError(f"Claude API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise TitleWriterError("Couldn't reach the Claude API (network)") from exc

        if response.stop_reason == "refusal":
            category = getattr(response.stop_details, "category", None) if response.stop_details else None
            raise TitleWriterError(f"Claude declined to write titles for this clip ({category})")
        if response.stop_reason == "max_tokens":
            raise TitleWriterError("Claude's answer was cut off (max_tokens)")
        text = next((b.text for b in response.content if b.type == "text"), "")
        log.debug("Claude titles (request %s): %s", getattr(response, "_request_id", "?"), text)
        return parse_suggestions(text, brief.clipskitty_title)


def compilation_title_writer(model: str = "claude-opus-5-5", effort: str = "medium", client=None) -> ClaudeTitleWriter:
    """Claude writing a compilation's titles, hook and description from its list of moments."""
    return ClaudeTitleWriter(model=model, effort=effort, client=client, system_prompt=COMPILATION_PROMPT,
                             schema=COMPILATION_SCHEMA)
