import json
import os
import random
import time
from pathlib import Path
from typing import Dict, List

import requests
import toml
from apify_client import ApifyClient

from qc_agent import filter_posts_with_qc
from utils.env import load_project_env
from utils.console import print_step, print_substep
from utils.posttextparser import posttextparser
from utils.subreddit import _contains_blocked_words
from utils.voice import sanitize_text

load_project_env()

# ==============================================================================
# ⚡ ZERO-CREDIT HYBRID ENGINE SETTINGS
# ==============================================================================
CACHE_FILE = Path("assets/temp/scrape_cache.json")
USED_POSTS_FILE = Path("assets/temp/used_posts.json")
CACHE_TTL_SECONDS = 6 * 3600  # 6 ghante tak cache valid rahega (0 extra calls)

SUBREDDITS = ['Glitch_in_the_Matrix', 'HighStrangeness', 'TrueOffMyChest', 'confessions', 'conspiracy', 'nosleep', 'AskReddit']

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
]


# ==============================================================================
# 💾 CACHE & DEDUPLICATION LAYER
# ==============================================================================
def _load_used_ids() -> set:
    if USED_POSTS_FILE.is_file():
        try:
            return set(json.loads(USED_POSTS_FILE.read_text(encoding="utf-8")))
        except Exception:
            return set()
    return set()


def _save_used_ids(used_ids: set) -> None:
    USED_POSTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USED_POSTS_FILE.write_text(json.dumps(sorted(used_ids), indent=2), encoding="utf-8")


def _load_cache() -> List[Dict]:
    if not CACHE_FILE.is_file():
        return []
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if time.time() - data.get("timestamp", 0) <= CACHE_TTL_SECONDS:
            return data.get("posts", [])
    except Exception:
        pass
    return []


def _save_cache(posts: List[Dict]) -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"timestamp": time.time(), "posts": posts}
    CACHE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


# ==============================================================================
# 🚀 LAYER 1: FREE DIRECT REDDIT JSON SCRAPER (0 APIFY CREDITS!)
# ==============================================================================
def _scrape_free_reddit_json(post_num: int, post_per_com: int, used_ids: set) -> List[Dict]:
    print_step("⚡ Running ZERO-CREDIT Direct Reddit JSON Engine...")
    collected: List[Dict] = []
    seen_ids = set(used_ids)

    shuffled_subs = SUBREDDITS.copy()
    random.shuffle(shuffled_subs)

    # Sirf utne hi subreddits hit karenge jitne posts chahiye (no wasted requests)
    for sub in shuffled_subs:
        if len(collected) >= post_num:
            break

        url = f"https://old.reddit.com/r/{sub}/top.json?t=week&limit={max(post_per_com * 3, 15)}"
        headers = {"User-Agent": "python:viralstudio:v4.0 (by /u/viralstudio_bot)"}

        try:
            resp = requests.get(url, headers=headers, timeout=12)
            if resp.status_code == 429:
                print_substep(f"Reddit rate-limited r/{sub}, pausing briefly...", style="yellow")
                time.sleep(2)
                continue
            if resp.status_code != 200:
                continue

            children = resp.json().get("data", {}).get("children", [])
            added_from_sub = 0

            for child in children:
                if added_from_sub >= post_per_com or len(collected) >= post_num:
                    break

                d = child.get("data", {})
                pid = d.get("id", "")
                if not pid or pid in seen_ids:
                    continue
                if d.get("over_18", False) or d.get("stickied", False):
                    continue

                body = d.get("selftext", "").strip()
                if body in ("[removed]", "[deleted]"):
                    continue

                permalink = d.get("permalink", "")
                collected.append({
                    "id": f"t3_{pid}",
                    "parsedId": pid,
                    "title": d.get("title", "").strip(),
                    "body": body,
                    "upVotes": int(d.get("ups", 0)),
                    "upVoteRatio": float(d.get("upvote_ratio", 0.0)),
                    "numberOfComments": int(d.get("num_comments", 0)),
                    "url": f"https://www.reddit.com{permalink}" if permalink.startswith("/") else d.get("url", ""),
                    "permalink": permalink,
                    "subreddit": sub,
                })
                seen_ids.add(pid)
                added_from_sub += 1

            print_substep(f"r/{sub}: +{added_from_sub} fresh posts (0 credits used)", style="green")
            time.sleep(0.4)  # Polite delay taaki block na ho

        except Exception as err:
            print_substep(f"Skipped r/{sub} ({type(err).__name__})", style="dim")
            continue

    return collected


def _fetch_comments_free_json(permalink: str, limit: int = 12) -> List[Dict]:
    """Lazy-loads comments ONLY for QC-approved posts (0 credits)."""
    if not permalink:
        return []
    url = f"https://www.reddit.com{permalink}.json?limit={limit}&sort=top"
    headers = {"User-Agent": "python:viralstudio:v4.0 (by /u/viralstudio_bot)"}
    try:
        resp = requests.get(url, headers=headers, timeout=12)
        if resp.status_code != 200:
            return []
        data = resp.json()
        if len(data) < 2:
            return []

        raw_comments = data[1].get("data", {}).get("children", [])
        parsed = []
        for c in raw_comments:
            cd = c.get("data", {})
            if c.get("kind") != "t1":
                continue
            parsed.append({
                "id": cd.get("id", ""),
                "parsedId": cd.get("id", ""),
                "body": cd.get("body", ""),
                "url": f"https://www.reddit.com{cd.get('permalink', '')}",
                "stickied": cd.get("stickied", False),
            })
        return parsed
    except Exception:
        return []


# ==============================================================================
# 🛡️ LAYER 2: ULTRA-LEAN APIFY FALLBACK (Sirf zaroorat padne par, 90% sasta)
# ==============================================================================
def _scrape_apify_lean(post_num: int, post_per_com: int, story_mode: bool, used_ids: set):
    api_key = os.getenv("APIFY_API_TOKEN", "").strip()
    if not api_key:
        raise ValueError("APIFY_API_TOKEN missing.")

    # 30 subreddits ki jagah sirf 4 random subreddits pick karega (massive credit save)
    num_subs = min(4, max(1, (post_num + post_per_com - 1) // max(1, post_per_com)))
    chosen_subs = random.sample(SUBREDDITS, num_subs)
    start_urls = [{"url": f"https://www.reddit.com/r/{s}/hot/"} for s in chosen_subs]

    print_step(f"🛡️ Lean Apify Fallback on {num_subs} subreddits: {', '.join(chosen_subs)}")

    input_values = {
        "startUrls": start_urls,
        "ignoreStartUrls": False,
        "searchPosts": True,
        "sort": "hot",
        # Story mode mein comments skip karne se Apify credits 5x-10x bachte hain!
        "skipComments": story_mode,
        "includeNSFW": False,
        "maxPostCount": post_per_com,
        "maxItems": post_num if story_mode else post_num * 4,
        "searchComments": False,
        "searchCommunities": False,
        "searchUsers": False,
        "searchMedia": False,
        "skipUserPosts": True,
        "skipCommunity": True,
        "includeMediaLinks": False,
        "maxComments": 0 if story_mode else 5,
        "scrollTimeout": 25,
        "navigationTimeout": 45,
        "maxRequestRetries": 3,
        "debugMode": False,
    }

    apify_client = ApifyClient(api_key)
    call_result = apify_client.actor("trudax/reddit-scraper-lite").call(run_input=input_values)
    if call_result is None:
        raise RuntimeError("Apify actor run failed.")

    items = apify_client.dataset((call_result.default_dataset_id if hasattr(call_result, "default_dataset_id") else call_result["defaultDatasetId"])).list_items().items
    posts = [
        item for item in items
        if item.get("dataType") == "post"
        and item.get("parsedId", item.get("id", "")) not in used_ids
    ]
    comments_by_post: Dict[str, List[Dict]] = {}
    for item in items:
        if item.get("dataType") == "comment" and item.get("postId"):
            comments_by_post.setdefault(item["postId"], []).append(item)

    return posts, comments_by_post


# ==============================================================================
# 🎬 PIPELINE FORMATTER
# ==============================================================================
def _format_post_for_pipeline(submission: dict, comments_by_post: dict, config: dict) -> dict:
    title = submission.get("title", "")
    body = submission.get("body", "")
    thread_id = submission.get("parsedId", submission.get("id", ""))
    thread_url = submission.get("url", submission.get("link", ""))

    if thread_url.startswith("/"):
        thread_url = "https://www.reddit.com" + thread_url

    content = {
        "thread_url": thread_url,
        "thread_title": title,
        "thread_id": thread_id,
        "is_nsfw": False,
        "comments": [],
        "thread_post": "",
    }

    story_mode = str(config["settings"]["storymode"]).lower() == "true"

    if story_mode:
        if config["settings"].get("storymodemethod", 1) == 1:
            content["thread_post"] = posttextparser(body)
        else:
            content["thread_post"] = body
    else:
        min_length = int(config["reddit"]["thread"]["min_comment_length"])
        max_length = int(config["reddit"]["thread"]["max_comment_length"])

        scraped_comments = comments_by_post.get(submission.get("id", ""), [])
        if not scraped_comments and submission.get("permalink"):
            scraped_comments = _fetch_comments_free_json(submission["permalink"])

        for comment in scraped_comments:
            comment_body = comment.get("body", "")
            if not comment_body or comment_body in ["[removed]", "[deleted]"]:
                continue
            if comment.get("stickied", False) or _contains_blocked_words(comment_body):
                continue
            sanitised = sanitize_text(comment_body)
            if not sanitised or not sanitised.strip():
                continue
            if not (min_length <= len(comment_body) <= max_length):
                continue

            content["comments"].append({
                "comment_body": comment_body,
                "comment_url": comment.get("url", ""),
                "comment_id": comment.get("parsedId", comment.get("id", "")),
            })

    return content


# ==============================================================================
# 🔥 MAIN ENTRY POINT
# ==============================================================================
def reddit_scraper() -> List[Dict]:
    config = toml.load("config.toml")
    story_mode = str(config["settings"]["storymode"]).lower() == "true"
    used_ids = _load_used_ids()

    print("\n--- ⚡ ZERO-CREDIT HYBRID REDDIT SCRAPER ---")
    post_num = int(input("Enter total number of posts to fetch: "))
    post_per_com = int(input("Enter max posts per subreddit: "))

    if post_per_com > post_num:
        post_per_com = post_num

    comments_by_post: Dict[str, List[Dict]] = {}
    posts: List[Dict] = []

    # 1. Check Local Cache first (0 credits, instant)
    cached_posts = [p for p in _load_cache() if p.get("parsedId", p.get("id")) not in used_ids]
    if len(cached_posts) >= post_num:
        use_cache = input(f"💾 Found {len(cached_posts)} fresh posts in local cache (0 credits). Use cache? (y/n): ").strip().lower()
        if use_cache.startswith("y"):
            posts = cached_posts[:post_num]

    # 2. Try Free Direct Reddit JSON Engine (0 credits)
    if not posts:
        posts = _scrape_free_reddit_json(post_num, post_per_com, used_ids)
        if posts:
            _save_cache(posts)

    # 3. Fallback to Ultra-Lean Apify ONLY if Free Engine returned nothing
    if not posts:
        if os.getenv("APIFY_API_TOKEN", "").strip():
            print_substep("Free engine returned 0 posts. Using the configured Apify fallback...", style="yellow")
            posts, comments_by_post = _scrape_apify_lean(post_num, post_per_com, story_mode, used_ids)
            if posts:
                _save_cache(posts)
        else:
            print_substep("Free Reddit search found no posts; paid Apify fallback is off because no token is configured.", style="yellow")

    if not posts:
        raise RuntimeError("Could not fetch any fresh Reddit posts from either Free Engine or Apify.")

    print("\nSelect Quality Control Mode:")
    print("  [1] AI Story Quality Review (Gemini + Groq)")
    print("  [2] Old Upvote Filter (ratio >= 0.9, upvotes >= 200)")
    print("  [3] No Filter (Keep all fetched posts)")
    mode = input("Enter choice (1/2/3): ").strip()

    if mode == "1":
        filtered_posts = filter_posts_with_qc(posts)
    elif mode == "2":
        filtered_posts = [
            p for p in posts
            if p.get("upVoteRatio", 0) >= 0.9 and p.get("upVotes", 0) >= 200
        ]
        print_substep(f"{len(filtered_posts)} posts passed old upvote filters.")
    else:
        filtered_posts = posts

    if not filtered_posts:
        raise ValueError("No posts passed Quality Control. Try fetching more posts.")

    # Mark approved posts as used so future runs never duplicate them
    for sub in filtered_posts:
        pid = sub.get("parsedId", sub.get("id", ""))
        if pid:
            used_ids.add(pid)
    _save_used_ids(used_ids)

    formatted_posts = [
        _format_post_for_pipeline(sub, comments_by_post, config)
        for sub in filtered_posts
    ]

    print_substep(f"Prepared {len(formatted_posts)} viral video job(s) with 0 wasted credits!", style="bold green")
    return formatted_posts


if __name__ == "__main__":
    reddit_scraper()