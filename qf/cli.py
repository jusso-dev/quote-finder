from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import click
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import LAST_RESULTS_PATH, ensure_dirs
from .db import db, init_db
from .ingest import fetch_video_meta, ingest_playlist, ingest_video
from .media import MediaError, make_clip, make_contact_sheet, make_gif, make_meme
from .search import Hit, search

console = Console()


def _save_last_results(hits: list[Hit]) -> None:
    ensure_dirs()
    LAST_RESULTS_PATH.write_text(json.dumps([h.to_dict() for h in hits], indent=2))


def _load_last_results() -> list[dict]:
    if not LAST_RESULTS_PATH.exists():
        return []
    return json.loads(LAST_RESULTS_PATH.read_text())


def _resolve_target(ref: str) -> dict:
    """Accept rank from last search ('1') or yt video id."""
    last = _load_last_results()
    if ref.isdigit():
        rank = int(ref)
        for h in last:
            if h["rank"] == rank:
                return h
        raise click.ClickException(f"no result with rank {rank} in last search")
    for h in last:
        if h["yt_id"] == ref:
            return h
    return {"yt_id": ref, "start": 0.0, "end": 0.0}


@click.group()
@click.version_option(__version__, prog_name="qf")
def main() -> None:
    """Find, clip, and gif quotes from YouTube videos."""
    init_db()


@main.command("index")
@click.argument("url")
@click.option("--no-whisper", is_flag=True, help="Skip Whisper fallback if captions missing.")
@click.option("--force", is_flag=True, help="Reindex even if already present.")
@click.option("--video", "is_video", is_flag=True, help="Treat URL as single video, not playlist.")
@click.option(
    "--cookies-from-browser",
    "cookies_from_browser",
    default=None,
    help="Browser to load YouTube cookies from (e.g. chrome, firefox, safari, brave). Needed for age-gated videos. Also via QF_COOKIES_FROM_BROWSER env var.",
)
def cmd_index(url: str, no_whisper: bool, force: bool, is_video: bool, cookies_from_browser: Optional[str]) -> None:
    """Ingest a playlist (or single video with --video)."""
    allow_whisper = not no_whisper

    def log(msg: str) -> None:
        console.print(f"[dim]·[/dim] {msg}")

    if is_video:
        meta = fetch_video_meta(url, cookies_from_browser=cookies_from_browser)
        result = ingest_video(
            meta,
            allow_whisper=allow_whisper,
            force=force,
            cookies_from_browser=cookies_from_browser,
            on_event=log,
        )
        console.print(f"[bold]{result.status}[/bold]: {result.title}")
        return

    indexed = skipped = failed = 0
    for r in ingest_playlist(
        url,
        allow_whisper=allow_whisper,
        force=force,
        cookies_from_browser=cookies_from_browser,
        on_event=log,
    ):
        if r.status == "indexed":
            indexed += 1
        elif r.status == "skipped":
            skipped += 1
        else:
            failed += 1
    console.print(f"\n[bold green]done[/bold green] — indexed:{indexed} skipped:{skipped} failed:{failed}")


@main.command("search")
@click.argument("phrase")
@click.option("-n", "--limit", default=10, show_default=True)
@click.option("-p", "--playlist", default=None, help="Restrict to playlist title.")
@click.option("--min-score", default=60.0, show_default=True, help="rapidfuzz partial_ratio threshold.")
@click.option("--window", default=3, show_default=True, help="Max ±segments to merge around each hit (longer phrases need higher).")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON.")
def cmd_search(phrase: str, limit: int, playlist: Optional[str], min_score: float, window: int, as_json: bool) -> None:
    """Search indexed transcripts for a phrase."""
    hits = search(phrase, limit=limit, playlist=playlist, min_score=min_score, window=window)
    _save_last_results(hits)

    if as_json:
        click.echo(json.dumps([h.to_dict() for h in hits], indent=2))
        return

    if not hits:
        console.print("[yellow]no matches[/yellow]")
        return

    table = Table(show_lines=True, header_style="bold")
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("score", justify="right", no_wrap=True)
    table.add_column("time", justify="right", no_wrap=True)
    table.add_column("title", overflow="fold")
    table.add_column("quote", overflow="fold", ratio=2)
    table.add_column("url", no_wrap=True)
    for h in hits:
        mins, secs = divmod(int(h.start), 60)
        ts = f"{mins}:{secs:02d}"
        table.add_row(str(h.rank), f"{h.score:.0f}", ts, h.title, h.text, h.url)
    console.print(table)
    console.print("[dim]use `qf clip N` or `qf gif N` with the row number[/dim]")


@main.command("clip")
@click.argument("ref")
@click.option("--pad", default=1.5, show_default=True, help="Seconds before/after to include.")
@click.option("-o", "--output", type=click.Path(dir_okay=False), default=None)
@click.option("--start", type=float, default=None, help="Override start (seconds).")
@click.option("--end", type=float, default=None, help="Override end (seconds).")
@click.option("--cookies-from-browser", "cookies_from_browser", default=None)
def cmd_clip(ref: str, pad: float, output: Optional[str], start: Optional[float], end: Optional[float], cookies_from_browser: Optional[str]) -> None:
    """Make MP4 clip from last search result rank, or yt video id (with --start/--end)."""
    target = _resolve_target(ref)
    s = start if start is not None else target.get("start", 0.0)
    e = end if end is not None else target.get("end", s + 5.0)
    out = Path(output) if output else None
    try:
        path = make_clip(target["yt_id"], s, e, pad=pad, out_path=out, cookies_from_browser=cookies_from_browser)
    except MediaError as err:
        raise click.ClickException(str(err))
    console.print(f"[bold green]clip:[/bold green] {path}")


@main.command("gif")
@click.argument("ref")
@click.option("--pad", default=0.5, show_default=True)
@click.option("--width", default=480, show_default=True)
@click.option("--fps", default=12, show_default=True)
@click.option("-o", "--output", type=click.Path(dir_okay=False), default=None)
@click.option("--start", type=float, default=None)
@click.option("--end", type=float, default=None)
@click.option("--cookies-from-browser", "cookies_from_browser", default=None)
def cmd_gif(ref: str, pad: float, width: int, fps: int, output: Optional[str], start: Optional[float], end: Optional[float], cookies_from_browser: Optional[str]) -> None:
    """Make GIF from last search result rank, or yt video id (with --start/--end)."""
    target = _resolve_target(ref)
    s = start if start is not None else target.get("start", 0.0)
    e = end if end is not None else target.get("end", s + 4.0)
    out = Path(output) if output else None
    try:
        path = make_gif(target["yt_id"], s, e, pad=pad, width=width, fps=fps, out_path=out, cookies_from_browser=cookies_from_browser)
    except MediaError as err:
        raise click.ClickException(str(err))
    console.print(f"[bold green]gif:[/bold green] {path}")


@main.command("meme")
@click.argument("ref")
@click.option("--top", "text_top", default="", help="Top caption. Default: empty.")
@click.option("--bottom", "text_bottom", default=None, help="Bottom caption. Default: quote text from result.")
@click.option("--at", type=float, default=None, help="Frame timestamp (seconds). Default: midpoint of result.")
@click.option("--width", default=720, show_default=True)
@click.option("-o", "--output", type=click.Path(dir_okay=False), default=None)
@click.option("--cookies-from-browser", "cookies_from_browser", default=None)
def cmd_meme(ref: str, text_top: str, text_bottom: Optional[str], at: Optional[float], width: int, output: Optional[str], cookies_from_browser: Optional[str]) -> None:
    """Make meme image from last search result rank, or yt video id (with --at)."""
    target = _resolve_target(ref)
    s = float(target.get("start", 0.0))
    e = float(target.get("end", s))
    midpoint = s + (e - s) / 2 if e > s else s
    frame_at = at if at is not None else midpoint
    bottom = text_bottom if text_bottom is not None else target.get("text", "")
    out = Path(output) if output else None
    try:
        path = make_meme(
            target["yt_id"], frame_at,
            text_top=text_top, text_bottom=bottom,
            width=width, out_path=out,
            cookies_from_browser=cookies_from_browser,
        )
    except MediaError as err:
        raise click.ClickException(str(err))
    console.print(f"[bold green]meme:[/bold green] {path}")


@main.command("scan")
@click.argument("ref")
@click.option("-n", "n_frames", default=12, show_default=True, help="Number of thumbnails.")
@click.option("--cols", default=4, show_default=True)
@click.option("--pad", default=3.0, show_default=True, help="Seconds before/after segment.")
@click.option("--thumb-width", "thumb_w", default=320, show_default=True)
@click.option("-o", "--output", type=click.Path(dir_okay=False), default=None)
@click.option("--cookies-from-browser", "cookies_from_browser", default=None)
def cmd_scan(ref: str, n_frames: int, cols: int, pad: float, thumb_w: int, output: Optional[str], cookies_from_browser: Optional[str]) -> None:
    """Contact sheet of frames around result. Pick one then `qf meme N --at T`."""
    target = _resolve_target(ref)
    s = float(target.get("start", 0.0))
    e = float(target.get("end", s))
    out = Path(output) if output else None
    try:
        path, times = make_contact_sheet(
            target["yt_id"], s, e,
            n=n_frames, cols=cols, pad=pad, thumb_w=thumb_w,
            out_path=out, cookies_from_browser=cookies_from_browser,
        )
    except MediaError as err:
        raise click.ClickException(str(err))
    console.print(f"[bold green]scan:[/bold green] {path}")
    for i, t in enumerate(times, start=1):
        console.print(f"  [dim]#{i}[/dim] --at {t:.2f}")


@main.command("list")
@click.option("--playlist", default=None)
def cmd_list(playlist: Optional[str]) -> None:
    """List indexed videos."""
    with db() as conn:
        if playlist:
            rows = conn.execute(
                "SELECT yt_id, title, channel, playlist, transcript_source, "
                "(SELECT COUNT(*) FROM segments s WHERE s.video_id = v.id) AS segs "
                "FROM videos v WHERE playlist = ? ORDER BY indexed_at DESC",
                (playlist,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT yt_id, title, channel, playlist, transcript_source, "
                "(SELECT COUNT(*) FROM segments s WHERE s.video_id = v.id) AS segs "
                "FROM videos v ORDER BY indexed_at DESC"
            ).fetchall()

    if not rows:
        console.print("[yellow]nothing indexed yet[/yellow]")
        return

    table = Table(header_style="bold")
    table.add_column("yt_id")
    table.add_column("title")
    table.add_column("channel")
    table.add_column("playlist")
    table.add_column("src")
    table.add_column("segs", justify="right")
    for r in rows:
        title = (r["title"][:50] + "…") if r["title"] and len(r["title"]) > 50 else (r["title"] or "")
        table.add_row(
            r["yt_id"], title, r["channel"] or "", r["playlist"] or "",
            r["transcript_source"] or "", str(r["segs"]),
        )
    console.print(table)


if __name__ == "__main__":
    main()
