from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .config import MEDIA_DIR, WHISPER_MODEL, SilentLogger, yt_dlp_base_opts


@dataclass
class Segment:
    start: float
    end: float
    text: str


class TranscriptError(Exception):
    pass


def fetch_captions(yt_id: str, languages: Iterable[str] = ("en", "en-US", "en-GB")) -> list[Segment]:
    """Try YouTube captions. Raise TranscriptError if unavailable."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        from youtube_transcript_api._errors import (
            NoTranscriptFound,
            TranscriptsDisabled,
            VideoUnavailable,
        )
    except ImportError as e:
        raise TranscriptError(f"youtube-transcript-api missing: {e}") from e

    try:
        api = YouTubeTranscriptApi()
        fetched = api.fetch(yt_id, languages=list(languages))
    except (NoTranscriptFound, TranscriptsDisabled, VideoUnavailable) as e:
        raise TranscriptError(f"no captions for {yt_id}: {type(e).__name__}") from e
    except Exception as e:
        raise TranscriptError(f"caption fetch failed for {yt_id}: {e}") from e

    segs: list[Segment] = []
    for item in fetched:
        text = (item.text or "").strip().replace("\n", " ")
        if not text:
            continue
        start = float(item.start)
        dur = float(item.duration)
        segs.append(Segment(start=start, end=start + dur, text=text))
    if not segs:
        raise TranscriptError(f"empty caption track for {yt_id}")
    return segs


def whisper_transcribe(yt_id: str, audio_path: Path, model_name: str = WHISPER_MODEL) -> list[Segment]:
    """Transcribe audio with faster-whisper. Lazy import."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise TranscriptError(
            "faster-whisper not installed. Install with: uv pip install 'quote-finder[whisper]'"
        ) from e

    model = WhisperModel(model_name, device="auto", compute_type="auto")
    segments_iter, _info = model.transcribe(str(audio_path), vad_filter=True)
    segs: list[Segment] = []
    for s in segments_iter:
        text = (s.text or "").strip()
        if not text:
            continue
        segs.append(Segment(start=float(s.start), end=float(s.end), text=text))
    if not segs:
        raise TranscriptError(f"whisper returned no segments for {yt_id}")
    return segs


def _find_audio_file(out_dir: Path, yt_id: str) -> Path | None:
    for ext in ("m4a", "mp3", "opus", "webm", "wav", "ogg", "aac"):
        candidate = out_dir / f"{yt_id}.{ext}"
        if candidate.exists():
            return candidate
    return None


def download_audio(yt_id: str, out_dir: Path = MEDIA_DIR, cookies_from_browser: str | None = None) -> Path:
    """Download audio for whisper. Tries bestaudio first, falls back to default format."""
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    cached = _find_audio_file(out_dir, yt_id)
    if cached:
        return cached

    template = str(out_dir / f"{yt_id}.%(ext)s")
    base_opts = {
        "outtmpl": template,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": SilentLogger(),
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}
        ],
        **yt_dlp_base_opts(cookies_from_browser),
    }

    format_attempts = [
        "bestaudio[ext=m4a]/bestaudio/best",
        None,  # let yt-dlp pick its default (bestvideo+bestaudio/best)
    ]

    last_err: Exception | None = None
    for fmt in format_attempts:
        opts = dict(base_opts)
        if fmt is not None:
            opts["format"] = fmt
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([f"https://www.youtube.com/watch?v={yt_id}"])
            found = _find_audio_file(out_dir, yt_id)
            if found:
                return found
        except Exception as e:
            last_err = e
            continue

    msg = f"audio not available for {yt_id}"
    if last_err:
        msg += f" ({last_err})"
    raise TranscriptError(msg)


def get_transcript(
    yt_id: str,
    allow_whisper: bool = True,
    cookies_from_browser: str | None = None,
) -> tuple[list[Segment], str]:
    """Returns (segments, source) where source is 'captions' or 'whisper'."""
    try:
        return fetch_captions(yt_id), "captions"
    except TranscriptError:
        if not allow_whisper:
            raise
    try:
        audio = download_audio(yt_id, cookies_from_browser=cookies_from_browser)
    except Exception as e:
        raise TranscriptError(f"audio download failed for {yt_id}: {e}") from e
    return whisper_transcribe(yt_id, audio), "whisper"
