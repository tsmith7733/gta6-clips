# gta6-clips

Turns GTA 6 streams from creators who've allowed clipping into YouTube Shorts.
**Clips Kitty** (a free desktop app) does the editing. This project decides
what gets clipped, credits the streamer, and makes sure nothing is published
without your approval.

| Phase | What it does | Status |
|---|---|---|
| 1 | One recorded stream → Clips Kitty → credited, titled clips waiting for review | ✅ built |
| 2 | Chat and audio spike scoring, spoiler filter | ✅ done, tested on a 19 h GTA 6 stream |
| 3 | Watch live streams and record several at once | ✅ done (YouTube), tested on a live GTA 6 stream |
| 4 | Review page | ✅ built |
| 5 | Publish approved clips, scheduled at peak times | ✅ built, waiting for YouTube to be connected in Clips Kitty |

## The rules it enforces

- **Only streamers marked `permission: true` in `streamers.yaml` are touched.** Anyone else is refused before anything is downloaded or sent to Clips Kitty.
- **Every description carries the streamer's credit line and channel link.**
- **Nothing is published without your approval.** It also refuses to run if Clips Kitty's own automation or auto-upload is switched on.

## Setup on Windows

You need four things on your PC:
- **Clips Kitty 2.1.0 or newer.** The Microsoft Store version is fine.
- **The GTA plugin installed in Clips Kitty** (see the next section).
- **Python 3.11 or newer.** Check with `py --version` in PowerShell. If it's missing, install it from python.org or with `winget install Python.Python.3.12`.
- *(Optional)* **A Claude API key** from https://console.anthropic.com, only if you turn on Claude-written titles (see step 3). It's pay-as-you-go, about 2-4 cents a clip.

### 1. Get the code

Either install Git (`winget install Git.Git`) and run:

```powershell
cd $env:USERPROFILE
git clone https://github.com/tsmith7733/gta6-clips
cd gta6-clips
```

or, on GitHub, click **Code → Download ZIP** and unzip it to `C:\Users\<you>\gta6-clips`.

### 2. Create the Python environment

Run this from the `gta6-clips` folder. It installs packages only inside this folder, in `.venv`:

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The commands below call `.venv\Scripts\python.exe` directly, so you don't need to "activate" anything or change PowerShell's script policy.

### 3. (Optional) Claude-written titles

By default, clips keep the title Clips Kitty writes, which is free. To have Claude write 3 title options and an on-screen hook for each clip instead:

```powershell
copy .env.example .env
notepad .env
```

Put your key after `ANTHROPIC_API_KEY=` and save (`.env` is never committed to git). Then set `enabled: true` under `llm:` in `config.yaml`.

### 4. Check Clips Kitty's settings

In Clips Kitty:
- **Settings → AI:** your AI provider (for example, Claude with your key).
- **Watch page:** automation **off**.
- **Settings → uploads:** auto upload **off**. Set the default privacy to **Private** if you can.

Then, with Clips Kitty open:

```powershell
.venv\Scripts\python.exe -m gta6clips check
```

It lists your streamers and reports anything that would stop a run.

## Install the GTA plugin

Clips Kitty 2.1.0 doesn't list the official GTA plugin in its Marketplace, and it rejects one permission the plugin asks for (`twitch.context.read`, which only newer Clips Kitty versions know). The plugin only uses that permission for optional Twitch details, so we install a copy with that one line removed. It's pinned to the version that was reviewed (0.4.1, commit `f1176c6`).

With Clips Kitty open, paste this into PowerShell. It prepares the plugin and shows what would be installed:

```powershell
$commit = "f1176c632acec146be70b60568e7c7b88abe286d"
$dest = "$env:USERPROFILE\ClipsKittyPlugins"
New-Item -ItemType Directory -Force $dest | Out-Null
Invoke-WebRequest "https://github.com/ColinGPT9/Grand-Theft-Auto-6-Clips-Kitty-Plugin/archive/$commit.zip" -OutFile "$dest\gta-plugin.zip" -UseBasicParsing
Expand-Archive "$dest\gta-plugin.zip" -DestinationPath $dest -Force
$folder = "$dest\Grand-Theft-Auto-6-Clips-Kitty-Plugin-$commit"
$manifest = "$folder\clipskitty.yaml"
[IO.File]::WriteAllText($manifest, (Get-Content $manifest -Raw).Replace(", twitch.context.read]", "]"))
$secretFile = Get-ChildItem "$env:LOCALAPPDATA\Packages\ClipsStudio.ClipsStudio_*\LocalCache\Local\Clips Studio\data\plugins\session.secret", "$env:LOCALAPPDATA\Clips Studio\data\plugins\session.secret" -ErrorAction SilentlyContinue | Select-Object -First 1
$h = @{ "X-Clips-Kitty-Session" = (Get-Content $secretFile.FullName -Raw).Trim() }
$body = @{ source = @{ kind = "folder"; path = $folder } } | ConvertTo-Json -Depth 3
$plan = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/plugins/plan" -Headers $h -ContentType "application/json" -Body $body
"ok: $($plan.ok)"; $plan.errors; $plan.warnings
```

If it prints `ok: True`, install it:

```powershell
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/plugins/install" -Headers $h -ContentType "application/json" -Body (@{ plan_id = $plan.plan_id } | ConvertTo-Json)
```

## Clip a recorded stream (Phase 1)

With Clips Kitty open:

```powershell
.venv\Scripts\python.exe -m gta6clips vod "https://www.youtube.com/watch?v=VIDEO_ID"
```

It does five things:
1. reads the video's channel and checks it against `streamers.yaml`
2. checks Clips Kitty is ready
3. sends the video to Clips Kitty in Gaming mode with the GTA plugin
4. waits for Clips Kitty to finish (a 2-hour stream can take 30-60 minutes)
5. adds the credit line and hashtags to each clip (plus 3 Claude title options and a hook, if you turned that on), and saves each clip as **pending review**

If you'd rather not keep the window open, add `--no-wait`, then collect the clips later with the job number it prints:

```powershell
.venv\Scripts\python.exe -m gta6clips wait JOB_ID
```

To see clips waiting for review:

```powershell
.venv\Scripts\python.exe -m gta6clips clips
```

Watch and fine-tune the clips in Clips Kitty's studio. Nothing is uploaded.

## Clip only the best moments (Phase 2)

Instead of sending a whole stream, `scan` finds the moments where chat blew up (lots of messages, "CLIP IT", "KEKW", "?????") or the streamer got loud. It sends just those few minutes to Clips Kitty, which is much faster.

It needs **ffmpeg**. Install it once:

```powershell
winget install Gyan.FFmpeg
```

Then open a new PowerShell window. Or download a portable ffmpeg and put the path to its `ffmpeg.exe` under `paths: ffmpeg:` in `config.yaml`. `check` tells you whether it's found.

First, see what it would pick without sending anything:

```powershell
.venv\Scripts\python.exe -m gta6clips scan "https://www.youtube.com/watch?v=VIDEO_ID" --dry-run
```

It downloads the chat replay and the audio (the audio is deleted after it's measured) and lists the moments with their times. If that looks right, run it again without `--dry-run`. It downloads just those minutes of video, sends them to Clips Kitty, and saves the clips for review. Running the same command again never sends a moment twice: it picks up anything left over, such as a full queue or a failed download.

Too many or too few moments? Change `threshold` under `scoring:` in `config.yaml` (lower sends more). YouTube streams use chat and audio. Twitch and Kick streams use audio only for now.

**Spoilers:** a clip whose stream title, clip title or speech mentions things like "ending", "final mission" or "spoilers", or with several spoiler messages in chat around it, is held as a possible spoiler. It stays out of the main list:

```powershell
.venv\Scripts\python.exe -m gta6clips clips --status spoiler_hold
```

The words are under `spoilers:` in `config.yaml`. This applies to `vod` too.

**Other games:** `scan` also takes the non-GTA streams of the streamers listed under `other_games: streamers:` in `config.yaml` (The Burnt Peanut: Rob Run, Halo...). The game's name comes from the stream title ("LIVE | ROB RUN | ..."). Those clips:
- skip the GTA plugin, so Clips Kitty's own finder picks the moment, following `other_games: focus:`;
- get the game's hashtag (`#RobRun`) instead of `#GTA6`, and titles that end in "| The Burnt Peanut Rob Run";
- go to the same review page and channel as the GTA ones;
- stay out of the driving-fail compilations.

Add a game under `other_games: games:` to give it its own hashtags.

## Clip streams while they're live (Phase 3)

`watch` keeps an eye on every permitted YouTube streamer. When one goes live with GTA 6 in the stream title, it records the stream in 1-minute pieces, reads the live chat, and scores it the same way `scan` does. A few minutes after a big moment it cuts that part out of the recording and sends it to Clips Kitty. The clips land in your review list like the others. Nothing is published.

```powershell
.venv\Scripts\python.exe -m gta6clips watch
```

Leave it running, with Clips Kitty open and the PC awake (set Windows sleep to Never while it runs). Ctrl+C stops it cleanly. Anything still in Clips Kitty is collected the next time you start `watch`. To try it for a short while, add `--minutes 30`.

**It's pickier than `scan`.** A VOD scan sees the whole stream before choosing; live it has to decide as it goes, so a moment is sent only when:

- its score is over `threshold` under `live: selection:` in `config.yaml` (4 by default),
- at least two signals agree (chat speed, hype words, loudness), so a raid saying hi or a loud game sound on its own isn't enough,
- it's the strongest moment in its 8 minutes, and
- no more than 3 windows went out that hour, unless it beats all of them.

After 45 minutes with nothing sent, the bar drops to 3.5, so a quieter stream still gets its best moments. His live chat is busy all the time, so a big laugh scores about 4–4.5 live; replayed minute by minute on the 19-hour GTA 6 stream, these settings sent about 30 windows, including 11 of its 12 strongest moments.

**Funny moments.** The GTA plugin only spots physical events (chases, crashes) in what's said, so it finds nothing in a moment that's funny because of a line he says. When that happens the window goes once more to Clips Kitty's own moment finder, which follows the "funny first" `focus` text in `config.yaml` and runs on Clips Kitty's AI setting (local Ollama here, so free). Turn it off with `fallback_to_clipskitty_finder: false`.

**GPU memory.** Clips Kitty's Ollama model, its Whisper transcription and its rendering share the graphics card. With gemma3:27b loaded (about 17 GB), transcription falls back to the CPU (weak captions) and after a few jobs renders fail with "CUDA error" (0 clips) until Clips Kitty is restarted. A smaller model (Settings → AI, for example gemma3:12b) avoids it. When a render does fail, `watch` sends that window again by itself after 5 minutes (up to 2 times, `windows.render_retries`), under a new file name so it's transcribed afresh; if it still fails you get a Discord message to restart Clips Kitty.

**Disk space:** recordings take about 4 GB an hour at 1080p. Pieces older than 2 hours are deleted (`retention_hours`). The windows sent to Clips Kitty are kept in `data\windows`.

**Other games:** a stream whose title doesn't mention GTA 6 isn't recorded. `--allow-non-gta` records it anyway (handy for a test). If he switches games mid-stream, the recording stops after two checks in a row (about 5 minutes).

## Twitch's top clips

Viewers already clip a Twitch stream's best moments. For each Twitch streamer in `streamers.yaml` with `permission: true`, `watch` asks Twitch every 2 hours (`twitch_clips.every_minutes`) for their most-viewed GTA 6 clips of the last 24 hours (at least `min_views`, and a review score of at least `min_score`, 60 = about 1,000 views; up to 3 per streamer and 6 per check). Each clip is cut from the stream's VOD with 45 s before it and 30 s after (`lead_in_seconds`, `tail_seconds`), so the Short gets its setup and you have slack to trim. Our exact-moments plugin makes the Short from the clipped time range plus 2 s each side, and passes the clip's Twitch title to the AI that writes the Short's title, and the clip lands on the review page with the streamer's credit, like any other. A clip without a VOD (deleted or subscriber-only) is used as it is. A clip is never sent twice, nor a second clip of the same moment. The score on the review page (1-99) comes from the views: 100 = 40, 1,000 = 60, 10,000 = 80; live clips get theirs from the chat spike on the same scale.

Needs the Twitch app keys (below). Preview what would be picked, without downloading anything:

```powershell
.venv\Scripts\python.exe -m gta6clips twitch-clips --dry-run
```

Without `--dry-run` it cuts and queues them right away; the running `watch` sends them to Clips Kitty. Twitch streamers aren't recorded live yet: only their clips are used.

## Driving-fail compilations

For each streamer in `config.yaml → compilations.streamers` (The Burnt Peanut), the watcher checks every new clip once an hour for a driving fail: a crash, a flip, a missed jump, a car in the canal. Claude Haiku looks at 8 frames of the clip's recording, its transcript and the live chat, so it catches the silent crashes too, for about 0.1 cent a clip. Once there are 5 unused fails rated 6/10 or better, the strongest 6 are cut from the original recordings (setup, fail and reaction, up to 10 s each, 60 s in all), joined, and sent to Clips Kitty like any other window. So the compilation gets the split layout, the credit line and a normal card on the review page. Claude Opus writes its title, hook and description from the list of fails. It's published only if you approve it, like every clip.

```powershell
.venv\Scripts\python.exe -m gta6clips compile --dry-run    # the fails found so far; no Claude calls
.venv\Scripts\python.exe -m gta6clips compile              # check new clips now and queue a compilation if there are enough
.venv\Scripts\python.exe -m gta6clips compile --drop 152   # leave clip 152's fail out: the compilation is rebuilt without it
```

To mine his finished streams for a best-of, run `hunt`. It reads each GTA 6 stream's chat replay for crash talk ("worst driver ever", "TOTALLED", "plane crashed"), has Claude Haiku check up to 40 of those moments per stream from frames read straight off YouTube's low-resolution stream (no full download), then downloads only the winners in HD and builds a compilation from the very best fails, mixed with the ones from your clips. Fails found this way are named `v<number>`.

```powershell
.venv\Scripts\python.exe -m gta6clips hunt                 # all his GTA 6 streams (one listing request)
.venv\Scripts\python.exe -m gta6clips hunt <stream link>   # just this one
```

If YouTube says a stream needs you to "confirm your age", `scan`, `hunt` and `compile` can use your YouTube sign-in. Sign in to YouTube in Firefox with an age-verified account and set `youtube_sign_in.browser: "firefox"` in `config.yaml`. Chrome and Edge encrypt their cookies so no other program can read them; a cookies.txt in `secrets/` (`youtube_sign_in.cookies_file`) works too. Signed in, yt-dlp needs a JavaScript runtime (Node or Deno) and `yt-dlp-ejs` (in requirements). The live watcher never uses the sign-in.

It refuses while a live stream is being recorded, because many YouTube reads at once can get the PC flagged as a bot and block the recording. A stream it already searched is skipped next time, except for moments it hasn't checked.

The card's notes list the clips it's made from. `--drop` works until you approve it. Needs `ANTHROPIC_API_KEY` in `.env`; without it compilations are off and everything else runs as before.

## The editor

The editor makes our Shorts look hand-edited: punch-in zooms on the peanut when he yells, a zoom with a shake and a flash on a crash, a slow "RUN IT BACK" replay, a freeze frame with a "BRUH", short captions, a hook in the first 2 seconds, and cuts that drop dead air. It works on the vertical video Clips Kitty rendered and writes a new file in `data\edits`. Nothing is uploaded.

```powershell
.venv\Scripts\python.exe -m gta6clips edit 171                     # a sample edit, from the clip's loud moments
.venv\Scripts\python.exe -m gta6clips edit 171 --plan my.plan.json # an edit plan written by hand (or by Claude, next)
```

Each edit is described by a plan (JSON): `keep` ranges, `zooms` (target `cam`, `game` or a `box`, `scale`, `shake`), `replays` (range, `speed`, `label`), `freezes`, `texts` (`top`/`middle`/`bottom`, size `s`/`m`/`l`), `flashes` and a `hook`, all in seconds of the Clips Kitty clip. Each edit's plan is saved next to it. 

**Claude edits (step 2).** `python -m gta6clips edit 171` has Claude (Opus) write the plan from 12 frames of the clip, its transcript and where it gets loud. The clip is rendered, then Claude looks at frames of its own render at each move (is the punch-in on his face, is the text readable and off his face) and fixes the plan once if needed. An edit costs about $0.10–0.25. The watcher does this by itself for new clips waiting for review (`editor.auto`, 2 every 10 minutes), and no new edit starts once the last 7 days' editing would pass `editor.weekly_budget_usd` ($10). `--note "..."` gives Claude a note for that clip; `--sample` makes a free plan without Claude.

On the review page an edited clip shows **Original** and **Edited by Claude** side by side, with Claude's reasons. Under them: write a suggestion and press **Edit again with this** (Claude redoes this clip with it), **Just save the suggestion**, or **Use the original**. Every suggestion is kept and given to Claude for all later edits, so it learns how you like them. When you approve a clip with a finished edit, **the edit is what gets uploaded** (the card says so); press **Use the original** first to upload Clips Kitty's version instead, or **Use Claude's edit** to switch back. A clip approved while Claude is still editing it waits and goes up when the edit is done. Clips Kitty can only publish its own renders, so the program uploads edits to Roasted Clipz itself (same rules: private with a scheduled time, credit checked, the same time slots); a music track's credit line is added to the description. That needs Roasted Clipz signed in once, as in [A second YouTube channel](#a-second-youtube-channel) but with `connect-youtube roasted_clipz`; until then a clip with an edit isn't uploaded (choose the original to send it through Clips Kitty).

**Sound (studio stage 1).** Claude can put sound effects into an edit (a boom on the crash, a whoosh into a replay, a pop on a text, a fail tune at the end) and a background track that fades in and out and dips whenever the clip gets loud. Levels are set against each clip's own loudness. The sounds live in `sounds/` (not in git): `sounds/sfx/` for effects, `sounds/music/` for tracks. Eight starter effects are made there by themselves (synthesised with ffmpeg, so there's no licence to worry about). Add better ones by dropping files in; they're used from the next edit. `python -m gta6clips sounds` lists them. Optionally describe a file in `sounds/sounds.yaml` so Claude knows what it is, and give a track's credit line if its licence asks for one:

```yaml
sfx/whoosh-6316.mp3: {description: "fast airy whoosh"}
music/late-night-drive.mp3: {description: "chill synthwave", credit: "Music: Late Night Drive by ..."}
sfx/too-loud.wav: {volume: 0.5}
```

Only use sounds and music you're allowed to put in a YouTube video (the YouTube Audio Library in YouTube Studio, or Pixabay's free sound effects and music), or Content ID will claim the Short. Turn sound off with `editor.sounds: false`.

**Motion (studio stage 2).** Zooms come in three styles: a **punch** (cut straight in on a yell or an impact), a **smooth** zoom that eases in and back out (to sit on a reaction), and a slow **push** that builds up to a payoff. Parts of a clip can play in slow motion or fast forward, with a speed ramp that eases in and out of it (normal, slow-mo on the hit, back to normal; the sound follows the speed). Cuts that jump to another place or moment can get a **whip** (a fast blurred slide) or a **zoom** transition (punching through with blur). A freeze frame can slowly push in. Claude picks these; the self-check looks at the result.

**Effects (studio stage 3).** Claude can lay a look over a stretch of a clip: a flickering **glitch** with grain, an **RGB split** on an impact, **black and white** for the "it's over" moment, a **vignette** for tension, or a colour **pop** on the payoff. A freeze frame or a replay can carry one over the whole of it (a black-and-white freeze on the fail). Every edit also gets a colour **grade**: punchy, warm, cool, cinematic, or none. Effects and the grade go under the text, so captions stay clean.

**Stickers and captions (studio stage 4).** Claude can put an **emoji** on a reaction (skull, crying-laughing, fire, shock, clown and about 20 more, drawn from Windows' own colour emoji font), an **arrow** pointing at the thing that's about to matter, or a **circle** around it. They pop in, move a little (an emoji breathes, an arrow pokes, a circle draws itself on) and fade out, and they follow punch-ins. Captions use **Montserrat Black** (`fonts/`, SIL Open Font License) with a border and soft shadow, shrunk to fit the frame. Stickers need Pillow (in `requirements.txt`).

**Animated captions (studio stage 5).** Each caption, and the hook, has a style: **pop** (scales in with a bounce, the default), **slam** (drops in big and shakes as it lands), **words** (word by word), **shake** (keeps shaking) or **plain**, and can have a word or two in **yellow**. A freeze's label slams in and a replay's pops. Styled captions are drawn with Pillow like the stickers; plain ones still use ffmpeg's drawtext, and both look the same once they're in.

**Editor v2: edits tied to what happens (2026-11-30).** The first editor saw 12 small frames (one every ~3 s), never saw the crash, and put the same zoom, boom, emoji and replay on every clip, so its edits felt random. Now it finds the moments that matter (loud spikes, sudden picture changes, chat spikes), looks at each as 8 frames a quarter second apart, plus the whole clip every 1.5 s, all as contact sheets. Claude writes a beat sheet first (setup, payoff, reaction, punchline, with what it saw or heard and when), may leave a clip as it is ("Claude left this clip as it is" on the review page), and every move must sit on a beat (a visual one on a beat it saw), or the plan goes back. The prompt asks for trimming plus 1-3 moves and has no default recipe.

**Learning from the numbers (editor step 4).** Once a week the watcher reads every uploaded Short's YouTube Analytics (read-only): views, how many **kept watching** instead of swiping away, how much of it was watched, likes, shares and subscribers. Claude puts each Short's numbers next to what it was (streamer, length, Claude's edit or the original, which moves the edit used, its hook, its time slot) and writes a **playbook**: a few lessons, each with the Shorts behind it and how sure it is, plus one **experiment** for the coming week. Every edit brief gets the lessons (your own suggestions win where they disagree), and clips with even numbers get the experiment (the test group) while odd ones are edited as usual (the control group). The next week's look compares the two groups and adopts, drops or continues the experiment. With only a few views per Short the lessons say "low" confidence, and it takes a few weeks before they mean much. The Published tab shows the playbook and each Short's numbers; Discord gets a summary. It needs the **YouTube Analytics API** switched on in your Google Cloud project (APIs & Services → Library) and the channel signed in with `connect-youtube`. The Claude call costs a few cents and counts against the editor's weekly budget. To run it now:

```powershell
.venv\Scripts\python.exe -m gta6clips insights
```

`--stats-only` only refreshes the numbers (no Claude). Settings are under `insights:` in `config.yaml`.

**What's trending (editor step 5).** The same weekly look also searches YouTube for other channels' GTA 6 Shorts of the past week ("GTA 6 streamer", "GTA 6 stream clips", "GTA 6 funny moments", and "<name> GTA 6" for each permitted streamer; English only, each search gets an equal share of the 60 Claude reads). Claude adds a **trending** part to the playbook, marked weaker than your own numbers: notes the editor tries where a clip fits, title ideas (shown to you and given to the compilation title writer) and the kinds of moments drawing views (shown to you only: trends never change which moments get clipped). It uses the YouTube Data API through the channel's sign-in, about 1,000 of the 10,000 daily quota units once a week, and no yt-dlp. The Published tab shows it with links to the Shorts behind each note. Settings are under `insights.trends:`.

## The music check

GTA 6's radio plays real, licensed songs, and YouTube blocks a Short with one in it (clip 107, "A Song Demands a New Car", was blocked for Fergie's "Glamorous"). Before you review a clip, Claude Haiku reads its transcript (sung lyrics show up there) and the live chat from that moment (people name the song or spell it out). A clip with a **likely** licensed song goes to the **Needs a fix** tab with a red note naming the song; **Send to review as is** brings it back if you disagree. A **possible** one only gets the warning on its card. Compilations never use a clip with a likely song. The watcher does this by itself every 10 minutes; `python -m gta6clips music-check [--clip ID]` runs it now. Each check costs about $0.0003. It can't catch an instrumental playing quietly that nobody mentions.

## Clip length and the quality check

Clips Kitty's own moment finders kept making 12–25 s clips that cut the story short. So this repo ships a small Clips Kitty plugin, `plugins\exact-moments` (no network; it only reads the transcript). We tell it the exact range and it makes one clip of that range, moving each end up to 4 s to a sentence break. Clips Kitty still does the split layout, captions, titles and rendering. The range is:

- for a Twitch clip: what viewers clipped, plus 2 s each side (`clipskitty.exact_moments.pad_seconds`);
- live: 30 s before the chat spike's peak to 8 s after it (chat reacts late), `live_before_peak` / `live_after_peak`.

These are tight on purpose: in YouTube Studio about 60% of viewers swiped away in the first seconds and the Shorts feed barely showed the clips, so a clip starts at the setup and ends just after the reaction (20–40 s, `clips.max_seconds` 45).

The plugin also tells the AI that writes the title what happened, so titles name the event instead of "WHAT IS HAPPENING?!": a Twitch clip's own title, or the live chat lines repeated most during the moment (laughs left out).

Install it, or update it after changing it (Clips Kitty open):

```powershell
.venv\Scripts\python.exe -m gta6clips install-plugin
```

Every new clip is then checked before it reaches the review page (`qa:` in `config.yaml`):

- **Too short** (under 30 s) **or cut off** at the start or end of its recording: sent back to Clips Kitty once with 15 s more on each side, when the recording has room. The short one is rejected with a note.
- **No sound**: Twitch mutes parts of a broadcast's VOD where it hears copyrighted music, while the clip viewers made keeps its sound. So a Twitch clip whose VOD cut is silent is made from the Twitch clip itself instead, and any clip that still has a silent stretch goes to Needs a fix.
- **No split screen** (Clips Kitty didn't find the webcam), or still too short: it goes to the **Needs a fix** tab instead of To review, saying why. There you can **Re-render** it, **Send to review as is**, or **Reject** it. For a missing split screen, draw the webcam box once for that streamer in Clips Kitty's Gaming layout editor and tick *Remember for this creator's next videos*, then Re-render: every later clip of theirs comes out split.

## Review clips (Phase 4)

```powershell
.venv\Scripts\python.exe -m gta6clips review
```

With more than one YouTube channel, the buttons above the tabs switch between them (Roasted Clipz for The Burnt Peanut, Cutscene Skipped for the Twitch streamers). Each shows only the clips going to that channel, with its own counts; the page remembers your choice.

Opens a page in your browser at `http://127.0.0.1:8770` (change the port with `review: port:` in `config.yaml`). It only answers on this PC.

- **To review**: watch each clip, pick one of its titles or write your own (up to 100 characters), then **Approve** or **Reject**. Captions and the description (with the credit line) are under each clip.
- **Spoilers**: clips held as possible spoilers. To approve one, tick **Not a spoiler** first. Undoing a decision on a spoiler puts it back here, never in the main list.
- **Approved** and **Rejected**: change a title, or undo the decision.

Approving writes the chosen title to Clips Kitty and checks that the clip's description there still has the streamer's credit; it refuses if the credit was removed. With `publish.auto_schedule: true` (the default), approving also uploads the clip at once into the next free time slot, private until then; if it can't be scheduled (YouTube off, quota, a failed check) the clip stays approved and the page says why. Otherwise approved clips are scheduled from the Approved tab (Phase 5, below).

Fine edits (framing, captions, trimming) happen in the Clips Kitty studio. When you re-render a clip there, Clips Kitty gives it a new number; the page notices and follows it, keeping your decision. The list refreshes itself every 30 seconds while `watch` adds clips.

### Start with Windows

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
```

This adds two Task Scheduler tasks, `gta6clips watch` and `gta6clips review`, which start a minute after you log on, under your account, with no window. `scripts\autostart.ps1` keeps each one running. Before the watcher starts, it waits for Clips Kitty, and opens Clips Kitty if it isn't answering after a minute. If either one stops, it's started again: 30 s later after a long run, and up to 10 min later after quick failures. The starts and stops are written to `logs\autostart.log`, console output goes to `logs\watch.*.log` and `logs\review.*.log`, and everything else goes to `logs\orchestrator.log` as usual. Don't also run `watch` or `review` by hand while these run. To take the tasks away (this also stops both), run the same command with `-Remove`.

### From your phone (Tailscale)

The PC still does all the work, so it has to be on, with `review` running. [Tailscale](https://tailscale.com) joins the PC and your phone in a private network; the page never goes on the open internet.

1. Install Tailscale on the PC and on your phone, and sign in to the same account on both.
2. On the PC, run `tailscale serve --bg 8770`. It prints the PC's address, such as `https://my-pc.tail1234.ts.net`. The first time, it may ask you to turn on HTTPS for your tailnet.
3. In `config.yaml`, set `review: remote: hosts:` to that name (without `https://`), and set `users:` to your Tailscale login. Then restart `review`.
4. On the phone, open the address, then use **Add to Home Screen** (Safari's Share menu, or Chrome's ⋮ menu). It opens full-screen, like an app.

Only that address, opened by a listed Tailscale login, gets in; with no `users` listed, nobody does. Previews on the phone are copies of Clips Kitty's renders kept in `data/previews` for two days.

## Publish on a schedule (Phase 5)

Approved clips go to YouTube through Clips Kitty, each **scheduled for a time slot**: it uploads right away as **private**, and YouTube makes it public at the slot's time. Nothing is ever uploaded public, and only approved clips are uploaded.

On the review page's **Approved** tab, press **Schedule approved clips**. You see the plan first (each clip, its title and its slot) and nothing uploads until you press **Upload**. Best-scoring clips get the earliest slots, one clip per slot. Or from PowerShell:

```powershell
.venv\Scripts\python.exe -m gta6clips publish          # show the plan
.venv\Scripts\python.exe -m gta6clips publish --yes    # upload it
```

**Slots** are in `config.yaml` under `publish:` (US Central by default): weekdays 3 PM and 8 PM, weekends noon, 3 PM and 8 PM. Gaming Shorts do best mid-afternoon (after school and work) and in the evening, weekends strongest. These are starting points: once the channel has views, YouTube Studio → Analytics → Audience → "When your viewers are on YouTube" shows the real peaks, so move the slots there.

Before each upload it re-checks that the streamer is permitted, the clip is approved and its description still has the credit line. Afterwards it compares what YouTube did with what was asked; the clip moves to **Published** with its link. It warns at 80 of YouTube's 100 uploads a day and stops at the limit.

### Connect YouTube in Clips Kitty (once)

Clips Kitty uploads with your own Google Cloud project, so nothing goes through anyone else's server.

1. Go to <https://console.cloud.google.com>, sign in with the Google account that owns your YouTube channel, and create a project (any name).
2. **APIs & Services → Library**: find **YouTube Data API v3** and press **Enable**.
3. **Google Auth Platform** (OAuth consent screen): choose **External**, give it a name and your email. Under **Audience**, add your own Google account as a **test user**.
4. **Clients → Create client → Desktop app**. Keep the client ID and secret (or download the JSON).
5. In Clips Kitty: **Settings → Publish to YouTube**, turn it on, add the client, press **Connect** and sign in with your channel's account. Then set its **default privacy to Private** (a safety net; this project always sends private anyway).

While the Google project's consent screen is in **Testing**, Google makes you reconnect about once a week; pressing **Publish app** on that screen stops that (Google shows an "unverified app" warning, which is fine for your own app).

**Important: YouTube's API audit.** YouTube has locked uploads from Google Cloud projects that haven't passed its API audit to private, permanently, so a scheduled clip would never go public. If that happens, the first upload shows **locked to private** and scheduling stops. The fix is YouTube's audit (free; Google Cloud console → YouTube API Services → audit and quota extension form), or uploading by hand from Clips Kitty. Start with one clip to find out.

## A second YouTube channel

Clips Kitty uploads to one channel (Roasted Clipz). Streamers whose entry in `streamers.yaml` has `youtube_channel: cutscene_skipped` go to the channel of that name in `config.yaml → publish.channels` instead (the Twitch streamers go to Cutscene Skipped). The program uploads those itself, with the same rules: only approved clips, always private with a scheduled time, credit checked first. Each channel has its own time slots. The review page shows where each clip goes.

Set it up once:

1. Create the channel under your Google login (YouTube → profile picture → Settings → Add or manage your channel(s) → Create a channel).
2. In the Google Cloud console, open the project you made for Clips Kitty → APIs & Services → Credentials → your OAuth client (Desktop app) → **Download JSON**. Save it as `secrets\youtube_client.json` in this folder (git ignores `secrets\`).
3. Sign in once and pick the new channel in Google's account picker:

```powershell
.venv\Scripts\python.exe -m gta6clips connect-youtube cutscene_skipped
```

For Claude's edits, sign in Roasted Clipz the same way (`config.yaml → publish.clipskitty_channel` says it's the channel Clips Kitty already uploads to, so the two share its time slots):

```powershell
.venv\Scripts\python.exe -m gta6clips connect-youtube roasted_clipz
```

The sign-in also asks to read the channel's YouTube Analytics (read-only), which the editor's weekly look at how clips did will use. It checks that the channel you picked has the handle in `config.yaml` (`@CutsceneSkipped`, `@roastedclipz`) and refuses any other. The sign-in is kept in `secrets\`, encrypted with Windows so only your Windows account on this PC can read it. Restart `review` and `watch` afterwards. Both channels share your project's 100 uploads a day.

## Phone notifications (Discord)

The program can ping you on Discord when a clip is ready for review (or held as a spoiler), when a stream starts or stops recording, when an upload goes through (with its YouTube link and time), and when something goes wrong (recording failing, a YouTube block, a failed render; the same problem at most every 30 minutes).

1. In Discord, pick a channel in your own server: **Edit Channel → Integrations → Webhooks → New Webhook → Copy Webhook URL**.
2. Add it to `.env`: `DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...` (treat it like a password).
3. Test it: `.venv\Scripts\python.exe -m gta6clips notify-test`, then restart `watch` and `review`.

Turn each kind on or off under `notify:` in `config.yaml`. Only titles and short status lines are sent, and nobody is @-mentioned. Approving still happens on the review page on your PC.

## Streamers

Edit `streamers.yaml`. Each entry needs:

| Field | What it's for |
|---|---|
| `name` | Shown in logs, and used for the streamer's hashtag |
| `platform` | `youtube`, `twitch` or `kick` |
| `channel_url` | The channel's link, e.g. `https://www.youtube.com/@TheBurntPeanut` |
| `permission` | `true` only once the creator allows clipping. Write it without quotes. |
| `permission_source` | Where that permission came from, for your records |
| `credit` | The line added to every description |
| `priority` | 1 is highest. Decides which streams get recorded first when several are live. |
| `hold_uploads_while_live` | Optional, `true` or `false`. With `true`, none of this streamer's clips is uploaded to YouTube while they're live (checked on Twitch). Approving one while they're live keeps it approved, and `watch` uploads it into the next free slot once they're offline (checked every 10 minutes). If their live status can't be checked, the clip waits too. |

A Twitch streamer, for example:

```yaml
  - name: Kai Racer
    platform: twitch
    channel_url: https://www.twitch.tv/kairacer
    permission: true
    permission_source: "Their clipping rules on <link>, checked 2026-11-20"
    credit: "🎥 Clip from Kai Racer: https://www.twitch.tv/kairacer"
    priority: 2
```

## Twitch API credentials (for Twitch streamers' top clips)

1. Go to https://dev.twitch.tv/console and log in with your Twitch account. Twitch requires two-factor authentication to be on.
2. Click **Register Your Application**.
3. Fill in a name (e.g. `gta6-clips-yourname`), the OAuth redirect URL `http://localhost`, category **Application Integration**, and client type **Confidential**.
4. Open the app under **Manage**. Copy the **Client ID**, click **New Secret**, and copy the secret.
5. Put both in `.env` as `TWITCH_CLIENT_ID` and `TWITCH_CLIENT_SECRET`.

## Logs and data

- `logs\watch.log` (the watcher), `logs\review.log` (the review page) and `logs\orchestrator.log` (every other command) have the full detail of every run. Look here first when something goes wrong.
- `data\orchestrator.db` is this project's own record of what was sent and each clip's status. Clips Kitty keeps its own library separately.

## Development

```powershell
.venv\Scripts\python.exe -m pytest              # all tests
.venv\Scripts\python.exe -m pytest tests\test_streamers.py -k permission   # one group
```

The tests use a fake Clips Kitty and a fake Claude, so they need no network, no API key and no Clips Kitty.
