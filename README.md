# quote-finder

A command-line tool that turns a YouTube playlist (or single video) into a searchable transcript index, then lets you fuzzy-search for a phrase and pull back the exact moment a clip, GIF, or meme can be cut from.

> _"Tell me where in this 40-video podcast playlist someone said 'second brain'"_ — get a ranked list of hits with timestamps in seconds, then run `qf clip 1` to mint an MP4 of the moment.

---

## What it does

1. **Index** — given a YouTube URL, fetches captions for every video (or transcribes with Whisper as a fallback) and stores them in a local SQLite database with FTS5 full-text search.
2. **Search** — fuzzy-matches a phrase against the transcript corpus using SQLite FTS5 to shortlist candidates and [rapidfuzz](https://github.com/rapidfuzz/RapidFuzz) to score them. Expands matches across adjacent caption segments so multi-sentence quotes are recovered as one hit.
3. **Cut** — pulls the source video once via `yt-dlp`, caches it, and uses `ffmpeg` to mint a clip, GIF, contact-sheet of candidate frames, or a meme image with caption text rendered over a chosen frame.

Everything runs locally. No API keys. No cloud transcription unless you opt into Whisper.

---

## How it works

```
   YouTube URL                                 phrase
        |                                         |
        v                                         v
+-------------------+                  +----------------------+
|  yt-dlp           |                  |  FTS5 prefilter      |
|  enumerate &      |                  |  (tokenized AND)     |
|  fetch metadata   |                  +-----------+----------+
+---------+---------+                              |
          |                                        v
          v                              +----------------------+
+-------------------+                    |  rapidfuzz score on  |
| youtube-transcript|                    |  expanding ±N window |
| -api  (captions)  |                    |  around each hit     |
+---------+---------+                    +-----------+----------+
          | (no captions)                            |
          v                                          v
+-------------------+                       sorted list of hits
| faster-whisper    |                       (rank, score, ts,
| local STT         |                        url, quote, ctx)
+---------+---------+                                |
          |                                          v
          v                              +-----------+----------+
+-------------------+                    |  qf clip / gif /     |
|  SQLite + FTS5    |                    |  meme / scan         |
|  segments table   |                    |  (ffmpeg + Pillow)   |
+-------------------+                    +----------------------+
```

### Module layout

| File | Responsibility |
| ---- | -------------- |
| `qf/cli.py`         | Click-based CLI — `index`, `search`, `clip`, `gif`, `meme`, `scan`, `list`. Resolves search-result rank back to a hit via `last_results.json`. |
| `qf/config.py`      | Paths (`$QF_HOME`, default `~/.qf`), Whisper model, font, yt-dlp option bundles (cookies, JS challenge solver). |
| `qf/db.py`          | SQLite schema: `videos`, `segments`, `segments_fts` (FTS5 with porter+unicode61 tokenizer). Triggers keep FTS in sync on insert/update/delete. |
| `qf/ingest.py`      | Enumerates playlists, upserts video metadata, replaces segment rows. Idempotent — skips already-indexed videos unless `--force`. |
| `qf/transcripts.py` | Tries YouTube captions first; falls back to `faster-whisper` on local audio downloaded by `yt-dlp`. |
| `qf/search.py`      | FTS5 candidate shortlist → rapidfuzz `partial_ratio` scoring → adjacent-segment window expansion (`_best_window`) to recover quotes that span captions. |
| `qf/media.py`       | `ffmpeg` wrappers for MP4 clipping, two-pass palette GIF, single-frame extraction, contact-sheet, and Pillow caption overlay for memes. |

### Design notes

- **Why two-stage matching.** FTS5 is fast but tokenized; fuzzy matches like `"strong opinions, loosely held"` against captions reading `"strong opinion loosely-held"` need rapidfuzz on top. FTS narrows the candidate pool; rapidfuzz scores the actual phrase.
- **Window expansion.** YouTube captions split on ~5-second chunks, so a long quote rarely lives in one segment. `_best_window` expands ±N segments around each hit and keeps the widest window whose score is within 5 points of the best — so the returned quote covers the whole utterance, not just the keyword segment.
- **GIFs.** Two-pass palettegen + paletteuse with Bayer dithering. Output quality is much better than single-pass GIF encoding.
- **Cache.** Source video is downloaded once per `yt_id` into `$QF_HOME/media/` and reused across clip/gif/meme/scan calls.

---

## Install

Requires Python 3.11+, `ffmpeg`, and a YouTube-capable network.

```bash
brew install ffmpeg
uv pip install -e .
# optional: local Whisper fallback for captionless videos
uv pip install -e '.[whisper]'
```

Alternatively, `pip install -e .` works fine.

---

## Usage

### Index a playlist

```bash
qf index 'https://www.youtube.com/playlist?list=PL...'
```

Per-video flags:

- `--video` — treat the URL as a single video, not a playlist.
- `--force` — re-index videos already present.
- `--no-whisper` — skip Whisper fallback if captions are missing (faster, less complete).
- `--cookies-from-browser chrome` — pull cookies for age-gated or members-only content (also via `QF_COOKIES_FROM_BROWSER`).

### Search

```bash
qf search "second brain"
qf search "strong opinions loosely held" --window 5 --min-score 70
qf search "..." --playlist "How I Built This" -n 20
qf search "..." --json
```

Results are written to `$QF_HOME/last_results.json` so the next subcommand can reference them by row number.

### Cut media

`REF` is either a rank from the last search (`1`, `2`, …) or a raw YouTube video id (with `--start/--end`).

```bash
qf clip 1                              # MP4 of result #1
qf gif 1 --width 640 --fps 15          # GIF of result #1
qf scan 1 -n 16 --cols 4               # 16-frame contact sheet to pick a meme frame
qf meme 1 --at 412.5 --top "WHEN"      # meme image at t=412.5s
qf list --playlist "How I Built This"  # what's indexed
```

### Configuration

| Env var | Default | Purpose |
| ------- | ------- | ------- |
| `QF_HOME`                  | `~/.qf`    | Data root (DB + media cache + outputs). |
| `QF_WHISPER_MODEL`         | `medium`   | `faster-whisper` model size (`tiny`/`base`/`small`/`medium`/`large-v3`). |
| `QF_MEME_FONT`             | auto       | Override the path used for meme captions (defaults to Impact / DejaVu Sans Bold). |
| `QF_COOKIES_FROM_BROWSER`  | unset      | Browser to pull YouTube cookies from (`chrome`, `firefox`, `safari`, `brave`, `edge`). |
| `QF_NO_REMOTE_SOLVER`      | unset      | Set to `1` to disable yt-dlp's remote JS-challenge solver. |

Outputs land in `$QF_HOME/clips/`, `$QF_HOME/gifs/`, `$QF_HOME/memes/`.

---

## Limitations and honest caveats

- **YouTube fights back.** Some videos return zero playable formats without browser cookies or a JS-challenge solver. The CLI surfaces both knobs; if a download still fails, that's why.
- **Caption quality is variable.** Auto-generated captions miss punctuation and occasionally mishear. The window-expansion logic recovers most multi-segment quotes but won't fix words that were never transcribed correctly. Use `--whisper` for higher-quality transcripts at the cost of GPU/CPU time.
- **No batched search.** One phrase per `qf search` invocation. Pipe via shell for now.
- **Single user, single host.** SQLite + filesystem cache — not designed for multi-user deployment.

---

## License

MIT.
