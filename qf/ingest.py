from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterator, Optional

import yt_dlp

from .config import yt_dlp_base_opts
from .db import db
from .transcripts import Segment, TranscriptError, get_transcript


@dataclass
class VideoMeta:
    yt_id: str
    url: str
    title: str
    channel: str
    duration: float
    playlist: Optional[str]


def enumerate_playlist(playlist_url: str, cookies_from_browser: str | None = None) -> tuple[str, list[VideoMeta]]:
    """Return (playlist_title, videos). Lazy/flat enumeration — no media download."""
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "noprogress": True,
        **yt_dlp_base_opts(cookies_from_browser),
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(playlist_url, download=False)

    playlist_title = info.get("title") or info.get("id") or playlist_url
    entries = info.get("entries") or []
    videos: list[VideoMeta] = []
    for e in entries:
        if not e:
            continue
        yt_id = e.get("id")
        if not yt_id:
            continue
        videos.append(
            VideoMeta(
                yt_id=yt_id,
                url=e.get("url") or f"https://www.youtube.com/watch?v={yt_id}",
                title=e.get("title") or "",
                channel=e.get("channel") or e.get("uploader") or "",
                duration=float(e.get("duration") or 0.0),
                playlist=playlist_title,
            )
        )
    return playlist_title, videos


def fetch_video_meta(video_url: str, cookies_from_browser: str | None = None) -> VideoMeta:
    ydl_opts = {
        "quiet": True, "no_warnings": True, "skip_download": True, "noprogress": True,
        **yt_dlp_base_opts(cookies_from_browser),
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(video_url, download=False)
    yt_id = info["id"]
    return VideoMeta(
        yt_id=yt_id,
        url=info.get("webpage_url") or f"https://www.youtube.com/watch?v={yt_id}",
        title=info.get("title") or "",
        channel=info.get("channel") or info.get("uploader") or "",
        duration=float(info.get("duration") or 0.0),
        playlist=None,
    )


def upsert_video(conn, meta: VideoMeta, source: str) -> int:
    cur = conn.execute(
        """
        INSERT INTO videos (yt_id, url, title, channel, duration, playlist, transcript_source)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(yt_id) DO UPDATE SET
            url=excluded.url,
            title=excluded.title,
            channel=excluded.channel,
            duration=excluded.duration,
            playlist=COALESCE(excluded.playlist, videos.playlist),
            transcript_source=excluded.transcript_source,
            indexed_at=datetime('now')
        RETURNING id
        """,
        (
            meta.yt_id,
            meta.url,
            meta.title,
            meta.channel,
            meta.duration,
            meta.playlist,
            source,
        ),
    )
    return cur.fetchone()["id"]


def replace_segments(conn, video_id: int, segments: list[Segment]) -> None:
    conn.execute("DELETE FROM segments WHERE video_id = ?", (video_id,))
    conn.executemany(
        "INSERT INTO segments (video_id, start, end, text) VALUES (?, ?, ?, ?)",
        [(video_id, s.start, s.end, s.text) for s in segments],
    )


def is_indexed(conn, yt_id: str) -> bool:
    row = conn.execute(
        """
        SELECT v.id FROM videos v
        WHERE v.yt_id = ?
          AND EXISTS (SELECT 1 FROM segments s WHERE s.video_id = v.id)
        """,
        (yt_id,),
    ).fetchone()
    return row is not None


@dataclass
class IngestResult:
    yt_id: str
    title: str
    status: str  # 'indexed' | 'skipped' | 'failed'
    source: Optional[str] = None
    segment_count: int = 0
    error: Optional[str] = None


def ingest_video(
    meta: VideoMeta,
    *,
    allow_whisper: bool = True,
    force: bool = False,
    cookies_from_browser: str | None = None,
    on_event: Optional[Callable[[str], None]] = None,
) -> IngestResult:
    log = on_event or (lambda _msg: None)

    with db() as conn:
        if not force and is_indexed(conn, meta.yt_id):
            log(f"skip (already indexed): {meta.title}")
            return IngestResult(meta.yt_id, meta.title, "skipped")

    try:
        log(f"transcript: {meta.title}")
        segments, source = get_transcript(
            meta.yt_id,
            allow_whisper=allow_whisper,
            cookies_from_browser=cookies_from_browser,
        )
    except TranscriptError as e:
        log(f"failed: {meta.title} — {e}")
        return IngestResult(meta.yt_id, meta.title, "failed", error=str(e))
    except Exception as e:
        log(f"failed (unexpected): {meta.title} — {e}")
        return IngestResult(meta.yt_id, meta.title, "failed", error=str(e))

    with db() as conn:
        vid = upsert_video(conn, meta, source)
        replace_segments(conn, vid, segments)

    log(f"ok ({source}, {len(segments)} segments): {meta.title}")
    return IngestResult(meta.yt_id, meta.title, "indexed", source=source, segment_count=len(segments))


def ingest_playlist(
    playlist_url: str,
    *,
    allow_whisper: bool = True,
    force: bool = False,
    cookies_from_browser: str | None = None,
    on_event: Optional[Callable[[str], None]] = None,
) -> Iterator[IngestResult]:
    log = on_event or (lambda _msg: None)
    title, videos = enumerate_playlist(playlist_url, cookies_from_browser=cookies_from_browser)
    log(f"playlist: {title} — {len(videos)} videos")
    for v in videos:
        yield ingest_video(
            v,
            allow_whisper=allow_whisper,
            force=force,
            cookies_from_browser=cookies_from_browser,
            on_event=log,
        )
