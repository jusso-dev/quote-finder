from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Optional

from rapidfuzz import fuzz

from .db import db


@dataclass
class Hit:
    rank: int
    score: float
    video_id: int
    yt_id: str
    title: str
    channel: str
    playlist: Optional[str]
    start: float
    end: float
    text: str
    context: str
    url: str  # includes &t= timestamp

    def to_dict(self) -> dict:
        return asdict(self)


_FTS_SAFE = re.compile(r"[^\w\s]+", re.UNICODE)


def _fts_query(phrase: str) -> str:
    """Build a forgiving FTS5 query: tokens AND'd with prefix match."""
    cleaned = _FTS_SAFE.sub(" ", phrase).strip()
    tokens = [t for t in cleaned.split() if t]
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"*' for t in tokens)


def _video_segments(conn, video_id: int) -> list:
    return conn.execute(
        "SELECT id, start, end, text FROM segments WHERE video_id = ? ORDER BY start",
        (video_id,),
    ).fetchall()


def _build_context(conn, video_id: int, segment_id: int, window: int = 1) -> str:
    rows = _video_segments(conn, video_id)
    idx = next((i for i, r in enumerate(rows) if r["id"] == segment_id), None)
    if idx is None:
        return ""
    lo = max(0, idx - window)
    hi = min(len(rows), idx + window + 1)
    return " ".join(r["text"] for r in rows[lo:hi]).strip()


def _best_window(conn, video_id: int, segment_id: int, phrase: str, max_window: int, drop_tol: float = 5.0) -> tuple[float, str, float, float]:
    """Expand around hit segment, return widest window whose score is within drop_tol of best."""
    rows = _video_segments(conn, video_id)
    idx = next((i for i, r in enumerate(rows) if r["id"] == segment_id), None)
    if idx is None or not rows:
        return 0.0, "", 0.0, 0.0
    p = phrase.lower()
    candidates = []
    for w in range(0, max_window + 1):
        lo = max(0, idx - w)
        hi = min(len(rows), idx + w + 1)
        text = " ".join(r["text"] for r in rows[lo:hi]).strip()
        score = float(fuzz.partial_ratio(p, text.lower()))
        candidates.append((score, w, text, float(rows[lo]["start"]), float(rows[hi - 1]["end"])))
    best_score = max(c[0] for c in candidates)
    valid = [c for c in candidates if c[0] >= best_score - drop_tol]
    score, _w, text, start, end = max(valid, key=lambda c: c[1])
    return score, text, start, end


def _format_url(yt_id: str, start: float) -> str:
    return f"https://youtu.be/{yt_id}?t={int(max(0, start))}"


def search(
    phrase: str,
    *,
    limit: int = 10,
    playlist: Optional[str] = None,
    candidate_pool: int = 200,
    min_score: float = 60.0,
    window: int = 3,
) -> list[Hit]:
    fts = _fts_query(phrase)
    hits: list[Hit] = []
    with db() as conn:
        rows: list = []
        if fts:
            sql = """
                SELECT s.id AS seg_id, s.start, s.end, s.text,
                       v.id AS video_id, v.yt_id, v.title, v.channel, v.playlist
                FROM segments_fts
                JOIN segments s ON s.id = segments_fts.rowid
                JOIN videos   v ON v.id = s.video_id
                WHERE segments_fts MATCH ?
            """
            params: list = [fts]
            if playlist:
                sql += " AND v.playlist = ?"
                params.append(playlist)
            sql += " LIMIT ?"
            params.append(candidate_pool)
            rows = conn.execute(sql, params).fetchall()

        # Fallback: no FTS hits → scan all segments and let rapidfuzz handle it.
        if not rows:
            sql = """
                SELECT s.id AS seg_id, s.start, s.end, s.text,
                       v.id AS video_id, v.yt_id, v.title, v.channel, v.playlist
                FROM segments s
                JOIN videos v ON v.id = s.video_id
            """
            params = []
            if playlist:
                sql += " WHERE v.playlist = ?"
                params.append(playlist)
            rows = conn.execute(sql, params).fetchall()

        scored = []
        for r in rows:
            wscore, wtext, wstart, wend = _best_window(
                conn, r["video_id"], r["seg_id"], phrase, max_window=window,
            )
            if wscore >= min_score:
                scored.append((wscore, wtext, wstart, wend, r))
        scored.sort(key=lambda t: (-t[0], t[2]))

        seen: set[tuple[int, int]] = set()
        for score, wtext, wstart, wend, r in scored:
            key = (r["video_id"], int(wstart))
            if key in seen:
                continue
            seen.add(key)
            ctx = _build_context(conn, r["video_id"], r["seg_id"])
            rank = len(hits) + 1
            hits.append(
                Hit(
                    rank=rank,
                    score=float(score),
                    video_id=r["video_id"],
                    yt_id=r["yt_id"],
                    title=r["title"] or "",
                    channel=r["channel"] or "",
                    playlist=r["playlist"],
                    start=float(wstart),
                    end=float(wend),
                    text=wtext,
                    context=ctx,
                    url=_format_url(r["yt_id"], wstart),
                )
            )
            if len(hits) >= limit:
                break
    return hits
