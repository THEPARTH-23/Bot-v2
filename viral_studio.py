import json
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

import requests
from rich.console import Console

from qc_agent import (
    GEMINI_API_KEYS,
    GEMINI_MODEL,
    GROQ_API_KEYS,
    GROQ_MODEL,
    _DEAD_KEYS,
)

console = Console()


# ==============================================================================
# 🌊 SHARED 13-KEY WATERFALL LLM HELPER
# ==============================================================================
def _call_waterfall_json(prompt: str) -> Optional[dict]:
    """Reuses the 6 Gemini + 7 Groq waterfall from qc_agent to return parsed JSON."""
    # 1. Groq keys (Fastest First)
    for idx, key in enumerate(GROQ_API_KEYS, start=1):
        tag = f"Groq #{idx}"
        if not key or tag in _DEAD_KEYS:
            continue
        try:
            url = "https://api.groq.com/openai/v1/chat/completions"
            headers = {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": GROQ_MODEL,
                "temperature": 0.4,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "Return ONLY valid JSON."},
                    {"role": "user", "content": prompt},
                ],
            }
            resp = requests.post(url, headers=headers, json=payload, timeout=10)
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"]
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                return json.loads(match.group(0))
        except requests.HTTPError as err:
            status = err.response.status_code if err.response is not None else 0
            if status in (400, 401, 403, 429):
                _DEAD_KEYS.add(tag)
        except Exception:
            continue

    # 2. Gemini keys (Backup)
    for idx, key in enumerate(GEMINI_API_KEYS, start=1):
        tag = f"Gemini #{idx}"
        if not key or tag in _DEAD_KEYS:
            continue
        try:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{GEMINI_MODEL}:generateContent?key={key}"
            )
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.4,
                    "responseMimeType": "application/json",
                },
            }
            resp = requests.post(url, json=payload, timeout=10)
            resp.raise_for_status()
            raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                return json.loads(match.group(0))
        except requests.HTTPError as err:
            status = err.response.status_code if err.response is not None else 0
            if status in (400, 401, 403, 429):
                _DEAD_KEYS.add(tag)
        except Exception:
            continue

    return None


# ==============================================================================
# ✍️ PLAN 2 & 4: AI HOOK REWRITER + SCRIPT CLEANER + VIRAL METADATA PACK
# ==============================================================================
def _basic_script_clean(text: str) -> str:
    """Local regex cleanup if all API keys are unavailable."""
    text = re.sub(r"(?i)\b(edit\s*\d*:|update\s*\d*:|tl;?dr:?).*$", "", text, flags=re.DOTALL)
    text = re.sub(r"\b(\d{2})\s*[fF]\b", r"\1 year old female", text)
    text = re.sub(r"\b(\d{2})\s*[mM]\b", r"\1 year old male", text)
    text = re.sub(r"\bAITA\b", "Am I the jerk", text)
    text = re.sub(r"\bAITAH\b", "Am I the jerk", text)
    text = re.sub(r"\bTIFU\b", "Today I messed up", text)
    return re.sub(r"\s+", " ", text).strip()


def rewrite_and_prepare_metadata(post_obj: dict) -> dict:
    """
    Upgrades the post's spoken script for high retention (removes Reddit fluff,
    adds a punchy 3-second hook) and prepares the viral upload metadata pack.
    """
    console.print("[bold cyan]✍️  Viral Studio: Polishing hook, cleaning script & generating metadata...[/bold cyan]")

    raw_title = str(post_obj.get("thread_title", ""))
    raw_post = post_obj.get("thread_post", "")
    is_list_post = isinstance(raw_post, list)
    body_text = " ".join(raw_post) if is_list_post else str(raw_post)

    prompt = (
        "You are a careful short-video story editor. Preserve source facts, uncertainty, and point of view. "
        "Never invent evidence, outcomes, dialogue, or motives. If the source is thin, keep it concise. "
        "Make the spoken hook clear and curious without promising something the story does not deliver. "
        "Shape the body into a natural spoken arc: who is involved, what they care about, what changes, and what the outcome means. "
        "Use concrete details already present, remove repetition and filler, and preserve the narrator's voice. "
        "Do not force a twist or revenge payoff. Create honest upload metadata.\n\n"
        f"ORIGINAL TITLE: {raw_title}\n"
        f"ORIGINAL BODY: {body_text[:2800]}\n\n"
        "Respond ONLY with JSON matching this schema:\n"
        "{\n"
        '  "spoken_hook": "...",\n'
        '  "cleaned_body": "...",\n'
        '  "viral_title": "...",\n'
        '  "description": "...",\n'
        '  "hashtags": "#redditstories #shorts ...",\n'
        '  "pinned_comment": "..."\n'
        "}"
    )

    ai_data = _call_waterfall_json(prompt)

    if ai_data:
        spoken_hook = str(ai_data.get("spoken_hook", raw_title)).strip()
        cleaned_body = str(ai_data.get("cleaned_body", "")).strip()

        if spoken_hook:
            post_obj["thread_title"] = spoken_hook
        if body_text and cleaned_body:
            if is_list_post:
                # Split cleanly into sentences for storymodemethod == 1
                sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned_body) if s.strip()]
                post_obj["thread_post"] = sentences if sentences else raw_post
            else:
                post_obj["thread_post"] = cleaned_body

        metadata = {
            "viral_title": str(ai_data.get("viral_title", raw_title)).strip(),
            "description": str(ai_data.get("description", "Watch till the end for the crazy twist!")).strip(),
            "hashtags": str(ai_data.get("hashtags", "#redditstories #shorts #storytime #viral")).strip(),
            "pinned_comment": str(ai_data.get("pinned_comment", "Who was actually in the wrong here? Drop your take below!")).strip(),
        }
        console.print(f"[green]✅ AI Hook Ready:[/green] {post_obj['thread_title']}")
        return metadata

    # Local fallback cleanup
    post_obj["thread_title"] = _basic_script_clean(raw_title)
    if body_text:
        cleaned = _basic_script_clean(body_text)
        post_obj["thread_post"] = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()] if is_list_post else cleaned

    return {
        "viral_title": f"{post_obj['thread_title'][:55]} (INSANE Twist)",
        "description": "You won't believe how this story ends. Watch till the very end!",
        "hashtags": "#redditstories #shorts #reels #storytime #askreddit #viral",
        "pinned_comment": "Be honest — what would YOU have done in this situation?",
    }


def save_upload_pack(video_path: Path, metadata: dict) -> Path:
    """Saves a copy-paste ready upload_pack.txt right next to the final video."""
    pack_path = video_path.with_name(f"{video_path.stem}_UPLOAD_PACK.txt")
    content = (
        "============================================================\n"
        "🚀 VIRAL UPLOAD PACK (COPY & PASTE)\n"
        "============================================================\n\n"
        f"📌 TITLE:\n{metadata.get('viral_title', '')}\n\n"
        f"📝 DESCRIPTION:\n{metadata.get('description', '')}\n\n"
        f"🏷️ HASHTAGS:\n{metadata.get('hashtags', '')}\n\n"
        f"💬 PINNED COMMENT (For Algorithm Boost):\n{metadata.get('pinned_comment', '')}\n"
    )
    pack_path.write_text(content, encoding="utf-8")
    console.print(f"[bold green]📦 Upload Pack saved:[/bold green] {pack_path}")
    return pack_path


# ==============================================================================
# ⚡ PLAN 3: ZERO DEAD-AIR PACING + AUDIO NORMALIZATION (A/V SYNC SAFE)
# ==============================================================================
def _get_media_duration(filepath: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(filepath),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return float(res.stdout.strip())
    except Exception:
        return 0.0


def tighten_tts_audio(thread_id: str) -> Optional[float]:
    """
    Removes boring dead-air silences (>0.35s) and normalizes loudness on all TTS mp3s
    BEFORE final_video.py stitches them, guaranteeing 100% A/V sync.
    Returns updated total duration in seconds.
    """
    clean_id = re.sub(r"[^\w\s-]", "", str(thread_id))
    mp3_dir = Path(f"assets/temp/{clean_id}/mp3")
    if not mp3_dir.is_dir():
        return None

    mp3_files = sorted(mp3_dir.glob("*.mp3"))
    if not mp3_files:
        return None

    console.print(f"[bold cyan]⚡ Pacing Engine: Trimming dead air & boosting loudness on {len(mp3_files)} audio clips...[/bold cyan]")
    total_duration = 0.0

    for mp3 in mp3_files:
        tmp_out = mp3.with_name(f"{mp3.stem}_tight.mp3")
        cmd = [
            "ffmpeg", "-y",
            "-i", str(mp3),
            "-af", "silenceremove=stop_periods=-1:stop_duration=0.35:stop_threshold=-38dB,loudnorm=I=-14:TP=-1.5:LRA=11",
            "-c:a", "libmp3lame", "-q:a", "2",
            str(tmp_out),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)

        new_dur = _get_media_duration(tmp_out) if res.returncode == 0 and tmp_out.is_file() else 0.0
        if new_dur >= 0.25 and tmp_out.stat().st_size > 1000:
            tmp_out.replace(mp3)
            total_duration += new_dur
        else:
            if tmp_out.is_file():
                tmp_out.unlink()
            total_duration += _get_media_duration(mp3)

    console.print(f"[green]✅ Dead air removed! Tightened total duration: {total_duration:.2f}s[/green]")
    return total_duration if total_duration > 0 else None


# ==============================================================================
# 🔥 PLAN 1: HORMOZI-STYLE WORD-BY-WORD CAPTIONS + HOOK DING SFX
# ==============================================================================
def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    centis = int(round((seconds - int(seconds)) * 100))
    if centis >= 100:
        secs += 1
        centis = 0
    return f"{hrs}:{mins:02d}:{secs:02d}.{centis:02d}"


def _build_hormozi_ass(video_path: Path, ass_path: Path) -> bool:
    """Transcribes word-level timestamps with faster-whisper and builds a punchy .ass subtitle file."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        console.print("[yellow]⚠️  faster-whisper not installed. Run: pip install faster-whisper[/yellow]")
        return False

    console.print("[bold cyan]🎙️  Hormozi Captions: Extracting word-by-word timestamps...[/bold cyan]")

    # Try NVIDIA GPU first, smoothly fallback to fast CPU int8
    model = None
    try:
        model = WhisperModel("base.en", device="cuda", compute_type="float16")
    except Exception:
        model = WhisperModel("base.en", device="cpu", compute_type="int8")

    segments, _ = model.transcribe(str(video_path), word_timestamps=True, vad_filter=True)

    words: List[Dict] = []
    for seg in segments:
        if not seg.words:
            continue
        for w in seg.words:
            clean_word = w.word.strip()
            if clean_word:
                words.append({"text": clean_word, "start": w.start, "end": w.end})

    if not words:
        console.print("[yellow]⚠️  No speech detected for captions.[/yellow]")
        return False

    ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hormozi,Arial Black,84,&H00FFFFFF,&H0000FFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,8,4,2,60,60,620,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events = []
    chunk_size = 3  # 3 words at a time = peak Shorts readability

    for i in range(0, len(words), chunk_size):
        chunk = words[i : i + chunk_size]
        for active_idx, active_word in enumerate(chunk):
            start_str = _ass_time(active_word["start"])
            # Extend slightly to next word so captions don't flicker
            next_start = chunk[active_idx + 1]["start"] if active_idx + 1 < len(chunk) else active_word["end"]
            end_time = max(active_word["end"], min(next_start, active_word["end"] + 0.15))
            end_str = _ass_time(end_time)

            styled_parts = []
            for j, w in enumerate(chunk):
                safe_txt = w["text"].upper().replace("{", "").replace("}", "")
                if j == active_idx:
                    # Bright Viral Yellow highlight + pop scale animation
                    styled_parts.append(
                        r"{\c&H0000FFFF&\t(0,60,\fscx114\fscy114)\t(60,120,\fscx100\fscy100)}"
                        + safe_txt
                        + r"{\r}"
                    )
                else:
                    styled_parts.append(safe_txt)

            line_text = " ".join(styled_parts)
            events.append(f"Dialogue: 0,{start_str},{end_str},Hormozi,,0,0,0,,{line_text}")

    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text(ass_header + "\n".join(events), encoding="utf-8")
    console.print(f"[green]✅ Generated {len(events)} Hormozi caption frames![/green]")
    return True


def apply_viral_post_production(video_path: Path, thread_id: str, metadata: dict) -> Path:
    """
    Burns Hormozi word-by-word captions + mixes a crisp hook ding SFX into the final video,
    and saves the copy-paste Upload Pack right beside it.
    """
    clean_id = re.sub(r"[^\w\s-]", "", str(thread_id))
    ass_rel_path = Path(f"assets/temp/{clean_id}/hormozi_captions.ass")
    has_captions = _build_hormozi_ass(video_path, ass_rel_path)

    final_viral_path = video_path.with_name(f"{video_path.stem}_VIRAL.mp4")

    if has_captions:
        console.print("[bold cyan]🎬 Burning Hormozi Captions + Mixing Hook SFX (GPU Accelerated)...[/bold cyan]")
        # Relative forward-slash path avoids Windows FFmpeg drive-letter colon errors
        ass_ffmpeg = ass_rel_path.as_posix()

        encoders = [
            ("NVIDIA NVENC GPU", ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21"]),
            ("CPU libx264", ["-c:v", "libx264", "-preset", "fast", "-crf", "20"]),
        ]

        rendered = False
        for label, codec_args in encoders:
            # Try with subtle 880Hz pop/ding SFX at 50ms + Hormozi captions
            cmd_sfx = [
                "ffmpeg", "-y",
                "-i", str(video_path),
                "-f", "lavfi", "-t", "0.18", "-i", "sine=frequency=880:sample_rate=44100",
                "-filter_complex",
                f"[0:v]ass='{ass_ffmpeg}'[v];"
                "[1:a]afade=t=in:st=0:d=0.01,afade=t=out:st=0.04:d=0.14,volume=0.16,adelay=50|50[sfx];"
                "[0:a][sfx]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]",
                "-map", "[v]", "-map", "[a]",
                *codec_args,
                "-c:a", "aac", "-b:a", "192k",
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                str(final_viral_path),
            ]
            res = subprocess.run(cmd_sfx, capture_output=True, text=True)
            if res.returncode == 0 and final_viral_path.is_file() and final_viral_path.stat().st_size > 10_000:
                console.print(f"[bold green]🔥 VIRAL MASTER READY ({label}):[/bold green] {final_viral_path}")
                rendered = True
                break

            # Fallback without SFX (captions only) in case of older FFmpeg amix syntax
            cmd_plain = [
                "ffmpeg", "-y",
                "-i", str(video_path),
                "-vf", f"ass='{ass_ffmpeg}'",
                *codec_args,
                "-c:a", "copy",
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                str(final_viral_path),
            ]
            res2 = subprocess.run(cmd_plain, capture_output=True, text=True)
            if res2.returncode == 0 and final_viral_path.is_file() and final_viral_path.stat().st_size > 10_000:
                console.print(f"[bold green]🔥 VIRAL MASTER READY ({label}):[/bold green] {final_viral_path}")
                rendered = True
                break

        if not rendered:
            console.print("[yellow]⚠️  Caption burn failed, keeping original rendered video.[/yellow]")
            final_viral_path = video_path
    else:
        final_viral_path = video_path

    save_upload_pack(final_viral_path, metadata)
    return final_viral_path