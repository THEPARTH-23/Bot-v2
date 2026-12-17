#!/usr/bin/env python
import math
import sys
import time
from pathlib import Path
from typing import Dict, NoReturn, Optional

from prawcore import ResponseException

from reddit_scraper import reddit_scraper
from utils import settings
from utils.cleanup import cleanup
from utils.console import print_markdown, print_step, print_substep
from utils.ffmpeg_install import ffmpeg_install
from utils.id import extract_id
from utils.version import checkversion
from video_creation.background import (
    chop_background,
    download_background_audio,
    download_background_video,
    get_background_config,
)
from video_creation.final_video import make_final_video
from video_creation.screenshot_downloader import get_screenshots_of_reddit_posts
from video_creation.voices import save_text_to_mp3
from viral_studio import (
    apply_viral_post_production,
    rewrite_and_prepare_metadata,
    tighten_tts_audio,
)

__VERSION__ = "4.0.0-VIRAL-STUDIO"

print(
    """
██████╗ ███████╗██████╗ ██████╗ ██╗████████╗    ██╗   ██╗██╗██████╗ ███████╗ ██████╗     ███╗   ███╗ █████╗ ██╗  ██╗███████╗██████╗
██╔══██╗██╔════╝██╔══██╗██╔══██╗██║╚══██╔══╝    ██║   ██║██║██╔══██╗██╔════╝██╔═══██╗    ████╗ ████║██╔══██╗██║ ██╔╝██╔════╝██╔══██╗
██████╔╝█████╗  ██║  ██║██║  ██║██║   ██║       ██║   ██║██║██║  ██║█████╗  ██║   ██║    ██╔████╔██║███████║█████╔╝ █████╗  ██████╔╝
██╔══██╗██╔══╝  ██║  ██║██║  ██║██║   ██║       ╚██╗ ██╔╝██║██║  ██║██╔══╝  ██║   ██║    ██║╚██╔╝██║██╔══██║██╔═██╗ ██╔══╝  ██╔══██╗
██║  ██║███████╗██████╔╝██████╔╝██║   ██║        ╚████╔╝ ██║██████╔╝███████╗╚██████╔╝    ██║ ╚═╝ ██║██║  ██║██║  ██╗███████╗██║  ██║
╚═╝  ╚═╝╚══════╝╚═════╝ ╚═════╝ ╚═╝   ╚═╝         ╚═══╝  ╚═╝╚═════╝ ╚══════╝ ╚═════╝     ╚═╝     ╚═╝╚═╝  ╚═╝╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝
"""
)
checkversion(__VERSION__)

reddit_id: str
reddit_object: Dict[str, str | list]


def _find_latest_rendered_video(since_ts: float) -> Optional[Path]:
    """Locates the newest .mp4 generated inside results/ after make_final_video()."""
    results_dir = Path("results")
    if not results_dir.is_dir():
        return None
    candidates = [
        p for p in results_dir.rglob("*.mp4")
        if not p.stem.endswith("_VIRAL") and p.stat().st_mtime >= since_ts - 2
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def render_single_post(post_obj: dict) -> None:
    """Full Viral Pipeline: AI Hook -> Voice -> Dead-Air Trim -> Clean BG -> Render -> Hormozi Captions + Upload Pack."""
    global reddit_id, reddit_object
    reddit_object = post_obj
    reddit_id = extract_id(reddit_object)
    reddit_object.setdefault("subreddit", settings.config.get("reddit", {}).get("thread", {}).get("subreddit", "AskReddit"))

    # 1. AI Hook Rewriter, Script Cleaner & Metadata Pack
    metadata = rewrite_and_prepare_metadata(reddit_object)

    print_step(f"Rendering Video: {reddit_object['thread_title']}")
    print_substep(f"Thread ID: {reddit_id}", style="bold blue")

    # 2. Generate Voiceover
    length, number_of_comments = save_text_to_mp3(reddit_object)

    # 3. Zero Dead-Air Pacing + Loudness Boost (keeps exact A/V sync)
    tight_length = tighten_tts_audio(reddit_id)
    if tight_length:
        length = tight_length
    length = math.ceil(length)

    # 4. Screenshots & Zero-Corruption Background Clip
    get_screenshots_of_reddit_posts(reddit_object, number_of_comments)
    if settings.config.get("settings", {}).get("storymode", True):
        from PIL import Image
        png_dir = Path(f"assets/temp/{reddit_id}/png")
        if png_dir.is_dir():
            blank = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
            for png in png_dir.glob("*.png"):
                if "title" not in png.name.lower():
                    blank.save(png)
    bg_config = {
        "video": get_background_config("video"),
        "audio": get_background_config("audio"),
    }
    download_background_video(bg_config["video"])
    download_background_audio(bg_config["audio"])
    chop_background(bg_config, length, reddit_object)

    # 5. Stitch Base Video
    render_start = time.time()
    make_final_video(number_of_comments, length, reddit_object, bg_config)

    # 6. Hormozi Word-by-Word Captions + Hook SFX + Upload Pack
    base_video = _find_latest_rendered_video(render_start)
    if base_video:
        apply_viral_post_production(base_video, reddit_id, metadata)
    else:
        print_substep("Could not locate output video in results/ for caption burn.", style="yellow")

    print_substep(f"Finished VIRAL video for thread {reddit_id}!", style="bold green")


def main(POST_ID=None) -> None:
    """Scrapes with 0 credits, filters via 13-key QC waterfall, and batch-renders viral videos."""
    approved_posts = reddit_scraper()
    total = len(approved_posts)

    for idx, post_obj in enumerate(approved_posts, start=1):
        print_step(f"=== VIRAL FACTORY: Video {idx} of {total} ===")
        try:
            render_single_post(post_obj)
        except Exception as err:
            print_substep(f"Failed on post {idx} ({post_obj.get('thread_title', '')}): {err}", style="bold red")
            print_substep("Skipping to next approved post...", style="yellow")
            continue


def shutdown() -> NoReturn:
    if "reddit_id" in globals():
        print_markdown("## Clearing temp files")
        cleanup(reddit_id)
    print("Exiting...")
    sys.exit()


if __name__ == "__main__":
    if sys.version_info.major != 3 or sys.version_info.minor not in [10, 11, 12, 13]:
        print("Please use Python 3.10 - 3.13.")
        sys.exit()

    ffmpeg_install()
    directory = Path().absolute()
    import toml
    config = toml.load(f"{directory}/config.toml")
    settings.config = config
    if config is False:
        sys.exit()

    if (
        not settings.config["settings"]["tts"].get("tiktok_sessionid", "")
        and config["settings"]["tts"]["voice_choice"] == "tiktok"
    ):
        print_substep("TikTok voice requires a sessionid!", "bold red")
        sys.exit()

    try:
        main()
    except KeyboardInterrupt:
        shutdown()
    except ResponseException:
        print_markdown("## Invalid credentials")
        shutdown()
    except Exception as err:
        config["settings"]["tts"]["tiktok_sessionid"] = "REDACTED"
        config["settings"]["tts"]["elevenlabs_api_key"] = "REDACTED"
        config["settings"]["tts"]["openai_api_key"] = "REDACTED"
        print_step(f"Version: {__VERSION__}\nError: {err}")
        raise err