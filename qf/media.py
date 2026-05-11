from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Optional

import yt_dlp

from .config import CLIPS_DIR, GIFS_DIR, MEDIA_DIR, MEME_FONT, MEMES_DIR, SilentLogger, yt_dlp_base_opts


class MediaError(Exception):
    pass


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        raise MediaError("ffmpeg not found on PATH. Install with: brew install ffmpeg")


def download_video(yt_id: str, out_dir: Path = MEDIA_DIR, cookies_from_browser: str | None = None) -> Path:
    """Download mp4 to local cache and return path. Idempotent."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for ext in ("mp4", "mkv", "webm"):
        cached = out_dir / f"{yt_id}.{ext}"
        if cached.exists():
            return cached

    template = str(out_dir / f"{yt_id}.%(ext)s")
    base_opts = {
        "outtmpl": template,
        "merge_output_format": "mp4",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": SilentLogger(),
        **yt_dlp_base_opts(cookies_from_browser),
    }

    format_attempts = [
        "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        None,
    ]

    last_err: Optional[Exception] = None
    for fmt in format_attempts:
        opts = dict(base_opts)
        if fmt is not None:
            opts["format"] = fmt
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([f"https://www.youtube.com/watch?v={yt_id}"])
            for ext in ("mp4", "mkv", "webm"):
                cached = out_dir / f"{yt_id}.{ext}"
                if cached.exists():
                    return cached
        except Exception as e:
            last_err = e
            continue

    msg = f"video download failed for {yt_id}"
    if last_err:
        msg += f" ({last_err})"
    raise MediaError(msg)


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise MediaError(f"command failed: {' '.join(cmd)}\n{proc.stderr}")


def make_clip(
    yt_id: str,
    start: float,
    end: float,
    *,
    pad: float = 1.5,
    out_path: Optional[Path] = None,
    cookies_from_browser: Optional[str] = None,
) -> Path:
    _require_ffmpeg()
    src = download_video(yt_id, cookies_from_browser=cookies_from_browser)
    s = max(0.0, start - pad)
    e = end + pad
    dur = max(0.5, e - s)

    out_path = out_path or (CLIPS_DIR / f"{yt_id}_{int(s)}-{int(e)}.mp4")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{s:.3f}",
        "-i", str(src),
        "-t", f"{dur:.3f}",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "20",
        "-c:a", "aac",
        "-b:a", "160k",
        "-movflags", "+faststart",
        str(out_path),
    ]
    _run(cmd)
    return out_path


def make_gif(
    yt_id: str,
    start: float,
    end: float,
    *,
    pad: float = 0.5,
    width: int = 480,
    fps: int = 12,
    out_path: Optional[Path] = None,
    cookies_from_browser: Optional[str] = None,
) -> Path:
    _require_ffmpeg()
    src = download_video(yt_id, cookies_from_browser=cookies_from_browser)
    s = max(0.0, start - pad)
    e = end + pad
    dur = max(0.3, e - s)

    out_path = out_path or (GIFS_DIR / f"{yt_id}_{int(s)}-{int(e)}.gif")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    palette = out_path.with_suffix(".palette.png")

    vf_common = f"fps={fps},scale={width}:-1:flags=lanczos"

    _run([
        "ffmpeg", "-y",
        "-ss", f"{s:.3f}", "-t", f"{dur:.3f}",
        "-i", str(src),
        "-vf", f"{vf_common},palettegen=stats_mode=diff",
        str(palette),
    ])
    _run([
        "ffmpeg", "-y",
        "-ss", f"{s:.3f}", "-t", f"{dur:.3f}",
        "-i", str(src),
        "-i", str(palette),
        "-lavfi", f"{vf_common} [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=5",
        str(out_path),
    ])
    palette.unlink(missing_ok=True)
    return out_path


_FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Impact.ttf",
    "/Library/Fonts/Impact.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]


def _resolve_font() -> Path:
    if MEME_FONT:
        p = Path(MEME_FONT)
        if p.exists():
            return p
        raise MediaError(f"QF_MEME_FONT not found: {MEME_FONT}")
    for c in _FONT_CANDIDATES:
        p = Path(c)
        if p.exists():
            return p
    raise MediaError("no meme font found. Set QF_MEME_FONT to a .ttf path.")


def _wrap_caption(text: str, max_chars: int = 28) -> str:
    import textwrap
    s = " ".join(text.split()).upper()
    return "\n".join(textwrap.wrap(s, max_chars)) or " "


def make_contact_sheet(
    yt_id: str,
    start: float,
    end: float,
    *,
    n: int = 12,
    cols: int = 4,
    pad: float = 3.0,
    thumb_w: int = 320,
    out_path: Optional[Path] = None,
    cookies_from_browser: Optional[str] = None,
) -> tuple[Path, list[float]]:
    """Grid of N frames spanning [start-pad, end+pad] w/ timestamp labels."""
    from PIL import Image, ImageDraw, ImageFont

    _require_ffmpeg()
    src = download_video(yt_id, cookies_from_browser=cookies_from_browser)
    s = max(0.0, start - pad)
    e = max(s + 0.5, end + pad)
    if n < 2:
        n = 2
    times = [s + (e - s) * i / (n - 1) for i in range(n)]

    out_path = out_path or (MEMES_DIR / f"{yt_id}_scan_{int(s)}-{int(e)}.jpg")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    font_path = _resolve_font()
    label_size = max(14, int(thumb_w * 0.075))
    font = ImageFont.truetype(str(font_path), label_size)

    tmp_dir = out_path.with_suffix(".tiles")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tile_paths: list[Path] = []
    try:
        for i, t in enumerate(times):
            tp = tmp_dir / f"{i:02d}.png"
            _extract_frame(src, t, thumb_w, tp)
            tile_paths.append(tp)

        first = Image.open(tile_paths[0])
        tw, th = first.size
        rows = (n + cols - 1) // cols
        gap = 6
        sheet_w = cols * tw + (cols + 1) * gap
        sheet_h = rows * th + (rows + 1) * gap
        sheet = Image.new("RGB", (sheet_w, sheet_h), "black")
        draw = ImageDraw.Draw(sheet)

        for i, tp in enumerate(tile_paths):
            r, c = divmod(i, cols)
            x = gap + c * (tw + gap)
            y = gap + r * (th + gap)
            tile = Image.open(tp)
            sheet.paste(tile, (x, y))
            mins, secs = divmod(times[i], 60)
            label = f"#{i+1}  {int(mins)}:{secs:05.2f}s"
            tx = x + 8
            ty = y + 8
            draw.text(
                (tx, ty), label, font=font, fill="white",
                stroke_width=max(2, label_size // 10), stroke_fill="black",
            )

        sheet.save(out_path, quality=88)
    finally:
        for tp in tile_paths:
            tp.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass
    return out_path, times


def _extract_frame(src: Path, at: float, width: int, out_png: Path) -> None:
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{max(0.0, at):.3f}",
        "-i", str(src),
        "-frames:v", "1",
        "-vf", f"scale={width}:-2",
        str(out_png),
    ]
    _run(cmd)


def _draw_caption(draw, font, text: str, img_w: int, y: int, *, anchor_top: bool, stroke: int) -> None:
    lines = text.split("\n")
    line_h = font.size + 6
    block_h = line_h * len(lines)
    y0 = y if anchor_top else y - block_h
    for i, line in enumerate(lines):
        bbox = draw.textbbox((0, 0), line, font=font, stroke_width=stroke)
        tw = bbox[2] - bbox[0]
        x = (img_w - tw) // 2 - bbox[0]
        draw.text(
            (x, y0 + i * line_h),
            line,
            font=font,
            fill="white",
            stroke_width=stroke,
            stroke_fill="black",
        )


def make_meme(
    yt_id: str,
    at: float,
    *,
    text_top: str = "",
    text_bottom: str = "",
    width: int = 720,
    out_path: Optional[Path] = None,
    cookies_from_browser: Optional[str] = None,
) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    _require_ffmpeg()
    src = download_video(yt_id, cookies_from_browser=cookies_from_browser)
    out_path = out_path or (MEMES_DIR / f"{yt_id}_{int(at)}.jpg")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    font_path = _resolve_font()
    frame_png = out_path.with_suffix(".frame.png")
    try:
        _extract_frame(src, at, width, frame_png)
        img = Image.open(frame_png).convert("RGB")
        img_w, img_h = img.size

        fontsize = max(18, int(img_w * 0.075))
        pad_y = max(10, int(img_w * 0.025))
        stroke = max(2, fontsize // 12)
        font = ImageFont.truetype(str(font_path), fontsize)
        draw = ImageDraw.Draw(img)

        max_chars = max(12, int(img_w / (fontsize * 0.55)))
        if text_top:
            _draw_caption(draw, font, _wrap_caption(text_top, max_chars),
                          img_w, pad_y, anchor_top=True, stroke=stroke)
        if text_bottom:
            _draw_caption(draw, font, _wrap_caption(text_bottom, max_chars),
                          img_w, img_h - pad_y, anchor_top=False, stroke=stroke)

        img.save(out_path, quality=92)
    finally:
        frame_png.unlink(missing_ok=True)
    return out_path
