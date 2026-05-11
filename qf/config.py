from pathlib import Path
import os

ROOT = Path(os.environ.get("QF_HOME", Path.home() / ".qf"))
DB_PATH = ROOT / "qf.db"
MEDIA_DIR = ROOT / "media"
CLIPS_DIR = ROOT / "clips"
GIFS_DIR = ROOT / "gifs"
MEMES_DIR = ROOT / "memes"
LAST_RESULTS_PATH = ROOT / "last_results.json"

WHISPER_MODEL = os.environ.get("QF_WHISPER_MODEL", "medium")
MEME_FONT = os.environ.get("QF_MEME_FONT") or None

# e.g. "chrome", "firefox", "safari", "brave", "edge"
COOKIES_FROM_BROWSER = os.environ.get("QF_COOKIES_FROM_BROWSER") or None

# YouTube now requires JS challenge solving. Enable remote solver by default
# unless user opts out. Set QF_NO_REMOTE_SOLVER=1 to disable.
USE_REMOTE_SOLVER = os.environ.get("QF_NO_REMOTE_SOLVER") not in ("1", "true", "yes")


def yt_dlp_cookie_opts(cookies_from_browser: str | None = None) -> dict:
    browser = cookies_from_browser or COOKIES_FROM_BROWSER
    if not browser:
        return {}
    return {"cookiesfrombrowser": (browser,)}


def yt_dlp_solver_opts() -> dict:
    """Opts to bypass YouTube's JS challenge.

    Without this OR a local deno runtime, signed-in / age-gated / some standard
    videos return zero playable formats. The remote solver fetches challenge
    JS from yt-dlp's GitHub on demand.
    """
    if not USE_REMOTE_SOLVER:
        return {}
    return {"remote_components": ["ejs:github"]}


def yt_dlp_base_opts(cookies_from_browser: str | None = None) -> dict:
    return {**yt_dlp_cookie_opts(cookies_from_browser), **yt_dlp_solver_opts()}


def ensure_dirs() -> None:
    for d in (ROOT, MEDIA_DIR, CLIPS_DIR, GIFS_DIR, MEMES_DIR):
        d.mkdir(parents=True, exist_ok=True)


class SilentLogger:
    """No-op logger for yt-dlp to keep its chatter off our output."""

    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass
