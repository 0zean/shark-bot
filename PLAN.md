# Shark Bot review plan

Review date: 2026-12-05. Scope: whole repo (`shark.py`, `cogs/`, `services/`, `extractors/`, `schemas/`, `utils/`), the
installed libraries in `.venv`, and the live `discordbot.service` deployment.

Each unit below is independent unless a dependency is stated, and is sized to be one commit/PR.
"Verified" says how the finding was checked; anything not reproduced end to end is labelled as such.

| # | Unit | Priority | Size |
|---|------|----------|------|
| 1 | Pin `davey` below 0.2 (silent audio) — **done, audio confirmed 2026-12-05** | P0 | one line + lock |
| 2 | Give production its own environment | P0 | ops, outside repo |
| 3 | Duration probing via `ffprobe` — **done** (deploy code before `uv sync`, see unit) | P1 | small |
| 4 | Track owns its file; temp-file lifecycle — **done** (not deployed to `/opt`) | P1 | medium |
| 5 | One per-guild session and one teardown path — **done** (not deployed to `/opt`) | P1 | medium |
| 6 | Idle-disconnect rule — **done** (not deployed to `/opt`) | P1 | small, after 5 |
| 7 | `/play` flow and playback errors — **done** (not deployed to `/opt`) | P1 | medium, after 5 |
| 8 | YouTube/SoundCloud extraction and yt-dlp config — **done** (not deployed to `/opt`) | P2 | small |
| 9 | `/name` and `/clean` — **done** (not deployed to `/opt`) | P2 | small |
| 10 | FFmpeg options — **done** (not deployed to `/opt`; Opus passthrough left as an option) | P2 | small |
| 11 | Bot setup, intents, dependencies — **done** (not deployed to `/opt`) | P2 | small |
| 12 | Tests and lint baseline — **done** | P3 | medium, after 4–6 |

---

## 1. Pin `davey` below 0.2 (the silent-audio bug) — P0

**Finding.** The FFmpeg side is fine. The audio is being dropped by listeners because it is not end-to-end encrypted.

- discord.py 2.7.1 (latest release, and `master` is the same) drives DAVE through `davey`, declared as `davey>=0.1.0`
  with no upper bound.
- `davey` 0.2.0 (published 2026-11-02) has a breaking change: `process_commit()` / `process_welcome()` no longer
  install keys. The caller must now call `prepare_transition()` and `execute_transition()`.
- discord.py never calls either (`grep` over `.venv/.../discord/` finds no call), so the session never gets an
  encryption key. `VoiceConnectionState.can_encrypt` stays false and `_get_voice_packet` sends plain Opus. Discord
  still relays the speaking flag (green ring), and every client in the E2EE call discards the frames. No exception is
  raised, which matches the clean logs.
- Commit `de8e75b` (2026-11-29, "Update dependencies") moved `uv.lock` from davey 0.1.6 to 0.2.0. The running service
  has the 0.2.0 `.so` mapped.

**Verified.** davey 0.2.0 release notes and migration guide; discord.py 2.7.1 and master source; lockfile history;
`/proc/<pid>/maps` of the live bot; `/var/log/discordbot.error.log` shows a clean voice handshake and no playback
errors since the update. The bot's exact `local` FFmpeg options were run through `discord.FFmpegOpusAudio` on
webm/m4a/mp3 test tones and produced the expected 503 packets for 10 s each.
**Not verified:** hearing audio after the pin. That needs a restart of the live bot and a person in a voice channel.

**Change.**
- `pyproject.toml`: add a direct constraint `"davey>=0.1.7,<0.2"` with a comment naming the reason and the removal
  condition (a discord.py release that calls `prepare_transition`).
- `uv lock && uv sync`, restart the service.

**Tradeoff.** Staying on 0.1.x gives up 0.2.0's hardening fixes. The alternative, patching discord.py's voice gateway
from this repo, would reach into library internals that change without notice. The pin is one reversible line.

**Check.** `python -c "import davey; print(davey.__version__)"` prints 0.1.7; `/play` is audible. If it is still
silent, set `logging.getLogger("discord.gateway").setLevel(logging.DEBUG)` and look for the MLS/transition lines.

**Question.** Did the silence start on or after 2026-11-29? If it started earlier, this is still a real defect but
there is a second cause to find.

---

## 2. Give production its own environment — P0 (ops; touches files outside the repo)

**Finding.** This is how unit 1 reached production.
- `/opt/discordbot/start-bot.sh` activates `/root/dev/discord-bot/.venv`. Any `uv sync` in the dev checkout changes
  production on its next restart.
- `/opt/discordbot` is a hand-copied tree, not a checkout: no `pyproject.toml`, no `uv.lock`, and a stale
  `utils/config_interface.py` that the repo deleted.
- `discordbot.service` has `ProtectHome=full`, which systemd rejects and ignores (logged at every start). A valid
  value would hide `/root` and break the shared venv. The service runs as root.
- `PrivateTmp=yes` is good: downloaded audio is removed when the service stops.

**Change (proposal, needs your go-ahead since it edits `/opt` and `/etc/systemd`).**
- Make `/opt/discordbot` a git checkout with its own venv: `uv sync --frozen`, `ExecStart=uv run --frozen python shark.py`.
- Fix `ProtectHome` (`yes` or `read-only`) once the venv no longer lives under `/root`; consider a non-root user.
- Deploy = `git pull && uv sync --frozen && systemctl restart discordbot`.

**Question.** Is sharing the dev venv deliberate (for convenience), or left over from setup?

---

## 3. Duration probing via `ffprobe` — P1

**Finding** (`utils/helper.py:74`, `services/music_service.py:153`, `extractors/cdn_extractor.py:22`).
- `get_audio_duration` downloads the whole file into memory and parses it with `soundfile`. libsndfile cannot read
  `.m4a`, `.mp4`, `.aac` or `.wma`, all of which are in `audio_types`. It raises `LibsndfileError`, which is not
  caught (only `aiohttp.ClientError` is). On the upload path the call is outside the `try`, so `/play` dies after
  `defer()` and the user sees "thinking…" forever, with the bot already in the channel.
- `asyncio.TimeoutError` from the 10 s timeout is also uncaught.
- The CDN-URL path (`/play search:<cdn link>`) has no size limit, so memory use is unbounded.
- The parse is synchronous on the event loop.

**Verified.** `sf.SoundFile` raises "Format not recognised" on m4a and webm test files; the production log has five
occurrences of that message. `ffprobe -show_entries format=duration` returns the right value for all three test files.

**Change.** Replace the body with `asyncio.create_subprocess_exec("ffprobe", "-v", "error", "-show_entries",
"format=duration", "-of", "csv=p=0", url)` under a timeout, returning `None` on any failure. Drop `soundfile` and the
direct `aiohttp` dependency. Works for URLs and local paths, reads only headers.

**Deploy order.** `soundfile` is gone from `uv.lock` but still installed in the shared venv. Copy the new
`utils/helper.py` to `/opt/discordbot` before running `uv sync`, or the old code will fail to import on restart.

**Tradeoff.** One short subprocess per upload instead of an in-process parse; in exchange every format FFmpeg can
play gets a duration and the memory spike goes away.

---

## 4. Track owns its file; temp-file lifecycle — P1

**Finding.**
- `Track.url` is either a remote URL or a local path. Two places rediscover which with `os.path.isfile()` and a
  `"cdn.discordapp.com" in url` substring (`music_service.py:176`, `music_cog.py:217`).
- Downloads are named `%(id)s.%(ext)s`. The same video queued twice, or in two guilds, shares one file. The first
  playback's `after` callback deletes it and the second fails. Two concurrent downloads of the same id write the same
  `.part` file.
- The file is deleted only in `after_playing`. It leaks when the queue is cleared (`/leave`, idle, alone), when
  `play_next` hits its `except` branch, and when a track never starts.
- No cap on duration or size: one request for a 10-hour video fills `/tmp`.

**Verified.** By reading; no test run.

**Change.**
- `Track` gains an explicit `local_path: Path | None` (or a `kind` enum). FFmpeg option choice and cleanup read
  that field. This removes the path-or-URL guessing.
- Unique file per queued track (`%(id)s-<uuid>.%(ext)s`). Simpler than reference counting; costs a re-download for
  duplicates, which is rare.
- One `discard(track)` function, called from the `after` callback, the error path, and queue clearing.
- yt-dlp `match_filter` for a max duration plus `max_filesize`, both in `configs.json`.
- Empty `DOWNLOAD_DIR` at startup (covers crashes; `PrivateTmp` already covers service restarts).

**Tradeoff.** A slightly richer `Track` model in exchange for removing an invalid-state guess made in two places.

---

## 5. One per-guild session and one teardown path — P1

**Finding.** Guild state is four parallel dicts keyed by guild id: `queue`, `last_activity`, `_song_length` in the
service and `last_channel` in the cog. Three teardown sites must clear them and have already diverged:

| Site | disconnect | queue | activity | song length |
|------|-----------|-------|----------|-------------|
| `/leave` (`music_cog.py:285`) | yes | yes | **no** | **no** |
| idle loop (`:91`) | yes | yes | yes | yes |
| left alone (`:345`) | yes | yes | yes | yes |
| bot kicked or moved by a moderator | n/a | **no** | **no** | **no** |

Consequences:
- All three sites disconnect first and clear the queue afterwards. `disconnect()` stops the player, the `after`
  callback schedules `play_next`, and it runs while the disconnect is still awaited. With an empty queue it posts
  "Queue is empty! 🕳️" right after "👋 Disconnected". With a non-empty queue it pops a track, fails with "Not
  connected to voice", posts the error and retries up to three more times, discarding a track each time.
- After a forced disconnect the old queue survives. The next `/play` announces the new track and plays the stale one.
- Stale `last_activity` entries make `get_inactive_guilds()` return dead guilds on every tick.

**Verified.** By reading against discord.py's `VoiceClient.disconnect` and `AudioPlayer.run`. Easy to confirm by hand:
`/leave` during playback posts "Queue is empty!".

**Change.**
- A small `GuildSession` (queue, text channel, idle-since timestamp) held in one `dict[int, GuildSession]` on the
  service. Removing the entry is the whole of state cleanup.
- One `_teardown(guild)` in the cog: drop the session (discarding queued files, unit 4), then disconnect. All three
  sites call it. `play_next` returns silently when there is no session.
- `on_voice_state_update`: when the member is the bot and `after.channel is None`, call the same teardown.

**Tradeoff.** One new class. It replaces four dicts and three copies of a rule, and it has four existing callers, so
it is not speculative. The cog keeps the Discord calls; the service keeps the state.

---

## 6. Idle-disconnect rule — P1 (after 5)

**Finding** (`music_service.py:83-115`, `music_cog.py:169`).
- `_song_length` adds every queued duration and is only reset on disconnect. After two hours of music the bot waits
  10 minutes plus two hours before leaving. Skipped tracks still count.
- A track with unknown duration (uploads that fail probing, live streams) adds nothing, so playback longer than
  `INACTIVITY_TIMER` is cut off mid-song. Playing state is never consulted.

**Verified.** By reading. The production log is consistent (disconnect 13 min after a 40 s play).

**Change.** Delete the song-length mechanism. Rule: a guild is idle when its voice client is not playing and
`INACTIVITY_TIMER` has passed since playback last stopped (or since connect). Stamp the session when a track ends;
the loop skips guilds where `voice_client.is_playing()`.

**Tradeoff.** The service asks the cog one question (is it playing) instead of estimating it from durations.

---

## 7. `/play` flow and playback errors — P1 (after 5)

**Findings** (`cogs/music_cog.py`).
- The bot joins voice before checking that `search` or `file` was given, and before extraction succeeds (`:132-150`).
- `connect()` only handles `ClientException`. A timeout or missing Connect permission leaves the interaction hanging.
  There is no app-command error handler, so any uncaught error does the same.
- `connect()` uses the default `self_deaf=False`. Music bots should self-deafen: less inbound traffic, and a privacy
  signal to users.
- If the bot is already in a different channel it plays there without saying so.
- `play_next` carries the first requester's `Interaction` for the whole chain (`:210-225`). Later "Now Playing"
  embeds use that user's colour and that channel regardless of who queued the track.
- Gap race: between a track ending and the scheduled `play_next`, `is_playing()` is false. A `/play` landing there
  calls `play_next` too; the second call hits "Already playing audio" after popping, then the retry loop discards up
  to three more tracks.
- The retry counter treats every exception as a bad track, including connection-state errors.
- Raw exception text is posted to the channel (`:241`).
- Two status checks around an `await` can label two concurrent requests "Now Playing".

**Change.**
- Order: validate input → extract → connect (`self_deaf=True`, handle `TimeoutError`) → enqueue → start if idle.
- Store requester id/colour on the queue entry and the text channel on the session; `play_next(guild)` takes no
  interaction.
- One "start if idle" function guarded by a per-session flag or `asyncio.Lock`, called from `/play` and from the
  `after` callback, so a pop is always followed by a successful `play()`.
- Catch `ClientException` (not a track fault: stop) separately from FFmpeg spawn errors (skip to next).
- `cog_app_command_error` that logs and sends an ephemeral follow-up.
- Replace manual guild checks with `@app_commands.guild_only()`; add `@app_commands.describe`.

**Tradeoff.** More state on the queue entry; removes a long-lived `Interaction` that was standing in for three
separate facts (channel, requester, guild).

---

## 8. Extraction and yt-dlp config — P2

**Findings.**
- `schemas/audio_model.py`: `YtDLP` declares three fields; pydantic drops the rest. `extractor_args`
  (`player_client`), `source_address` and `nocheckcertificate` in `configs.json` have never been applied.
  Verified: `model_dump()` returns only `format`, `noplaylist`, `cookiefile`. The recurring "The page needs to be
  reloaded" errors in the production log may be related to the missing `player_client`; not confirmed.
- `nocheckcertificate: true` would disable TLS verification if it were applied. Remove it from the JSON.
- `youtube_extractor.py:37` always uses `ytsearch:<input>`, including for full YouTube URLs, so a URL is resolved by
  search ranking. `clean_youtube_url` is also applied to plain text ("what is love?" loses its "?").
- Routing by `ytsearch:` does mean arbitrary URLs are never fetched. Keep that property.
- `soundcloud_extractor.py:32`: a set/playlist URL has no `info["url"]` and raises `KeyError` (caught generically).
- SoundCloud still streams a signed URL while YouTube downloads; the URL can expire while queued.
- `cookiefile` and `NameService`'s text files are relative to the working directory; `load_config` is relative to
  `__file__`.
- Extractors and the service receive the whole `BotConfig` but use one field each.
- yt-dlp logs to stdout rather than the logging tree.

**Change.**
- `YtDLP`: declare the fields you want and set `extra="forbid"` so a typo in the JSON fails at startup.
- YouTube: if the input is a `youtube.com`/`youtu.be` URL, clean it and extract directly; otherwise `ytsearch1:`.
- SoundCloud: decide (see question), handle the playlist case explicitly.
- Resolve data-file paths from one project-root constant. Pass `logger=` to yt-dlp.

**Question.** Should SoundCloud also download, for consistency with YouTube, or is streaming it deliberate?

---

## 9. `/name` and `/clean` — P2

**Findings** (`cogs/name_cog.py`).
- `/name` looks the member up with `guild.get_member()`. Without the members intent the cache often misses, and
  there is no `else`, so the command never answers. `interaction.user` is already the `Member`.
- About 1% of name/town pairs exceed Discord's 32-character nickname limit (1,924 of 183,000) and fail with HTTP 400.
- `/clean` has no permission requirement and no upper bound on `limit`; anyone can trigger a very long history scan.
- The count relies on the bot's own deferred "thinking" message being purged (`limit + 1`, `len(deleted) - 1`).
- `asyncio.sleep` then delete, instead of `delete_after`.

**Change.** Use `interaction.user`; regenerate or truncate over-long names in `NameService`.
`@app_commands.default_permissions(manage_messages=True)`, `app_commands.Range[int, 1, 500]`, `defer(ephemeral=True)`
with an ephemeral follow-up (no off-by-one, nothing to delete), `@app_commands.guild_only()`.

---

## 10. FFmpeg options — P2

**Findings** (`utils/configs.json`).
- `"options": "-vn -fflags nobuffer+fastseek"` lands after `-i`, so `-fflags` applies to the output muxer where
  `nobuffer` and `fastseek` mean nothing. Harmless today (verified: output is valid) but misleading.
- `-loglevel error` in `before_options` is overridden by the `-loglevel warning` discord.py appends later.
- `stream` options are only valid for HTTP input. With a local file FFmpeg exits 1 ("Option reconnect not found",
  verified). Selection currently depends on the URL sniffing removed in unit 4.
- Discord CDN URLs get the `local` set and so have no reconnect flags.

**Change.** Options become `-vn` only. Two sets keyed on the track kind from unit 4: file (no network flags) and
HTTP (reconnect flags), with CDN URLs using the HTTP set.

**Optional, measure first.** YouTube `bestaudio` is usually already Opus at 48 kHz. `FFmpegOpusAudio.from_probe`
(or `codec="copy"` when the probe says Opus) skips re-encoding and removes most FFmpeg CPU per stream. It costs one
`ffprobe` per track and gives up the fixed 128 kbps output. Worth it only if CPU on the host is a concern.

---

## 11. Bot setup, intents, dependencies — P2

**Findings.**
- `intents.message_content = True` is a privileged intent the bot does not use (slash commands only).
  `Intents.default()` also subscribes to message, reaction and typing events for every guild.
- `tree.sync()` runs on every start. Discord rate-limits command registration; the convention is to sync on demand.
- `pyproject.toml`: `asyncio` (a PyPI placeholder for the stdlib module), `dave-py` (disnake's binding; discord.py
  uses `davey`) and `uvloop` (never installed as the loop) are unused. `deno` is used by yt-dlp; keep it.
- `shark.py`: the "load env first" comment and `# noqa: E402` imports guard against import-time `os.getenv`, which no
  module does. `config` and `intents` are module globals.
- `utils/helper.py` imports `discord` for `get_user_voice_channel`, which nothing calls; `utils/config.py` has an
  unused import. `BotConfig` re-exports `AudioConfig` under new names.
- `extra={...}` log fields are not in the format string, so they are never printed.
- README says Python 3.11+ and "stream"; the project requires 3.12.11 and downloads.

**Change.**
- `Intents.none()` plus `guilds` and `voice_states`; `command_prefix=commands.when_mentioned`; `max_messages=None`.
- Sync via an owner-only command, or keep sync-on-boot and write down why (small bot, rare restarts).
- Remove the three unused dependencies, or call `uvloop.run(main())` if you want it.
- Move construction into `main()`; delete dead helpers; fold `BotConfig` into `AudioConfig` or keep one of them.
- Add the extras to the log format or drop them. Update the README.

**Memory note.** The live process sits at about 148 MB RSS idle after 8 hours. The intents and cache change is the
main lever; unit 3 removes the only large transient allocation.

---

## 12. Tests and lint baseline — P3 (after 4–6)

**Finding.** No tests. `ruff check` reports 9 fixable issues; `mypy` reports 7 errors, 4 of which are real typing
gaps (`music_cog.py:136`, `:208`, `youtube_extractor.py:55`).

**Change.** `pytest` + `pytest-asyncio` in the dev group. Cover what units 4–6 make testable without Discord:
session lifecycle and teardown, the idle rule, extractor selection, file validation, `Track` cleanup, nickname
length. Clear the ruff and mypy output; add `types-yt-dlp` or a mypy override.

---

## What is already sound (keep)

- Services are constructed in `setup_hook` and handed to cogs; the service module does not import `discord`.
- The `TrackExtractor` protocol has three real implementations, so it pays for itself. It belongs in `extractors/`.
- yt-dlp runs in `asyncio.to_thread`; the `after` callback uses `run_coroutine_threadsafe` correctly.
- Secrets (`.env`, `cookies.txt`) are git-ignored.
- Not recommended: the `core/ repositories/ infrastructure/` layout from `.github/copilot-instructions.md`. Nothing
  in this bot has a second storage backend or a second caller that would justify those layers.

## Decisions (2026-12-05)

1. Silence predates the 2026-11-29 commit by the owner's recollection; the davey pin fixed it regardless.
2. The shared dev venv stays: one environment, less disk on the VPS. Unit 2 shrinks to: copy code deliberately,
   deploy code before syncing dependencies, and fix the invalid `ProtectHome=full` line.
3. SoundCloud keeps streaming (unit 8: only handle the playlist `KeyError`).
4. Limits for unit 4: 20 minutes maximum track length, 300 MB maximum download.
