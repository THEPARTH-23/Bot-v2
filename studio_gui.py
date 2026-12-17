import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

try:
    import tomlkit
    HAS_TOMLKIT = True
except ImportError:
    import toml
    HAS_TOMLKIT = False

app = Flask(__name__)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.toml"
RESULTS_DIR = BASE_DIR / "results"
CACHE_FILE = BASE_DIR / "assets/temp/scrape_cache.json"
USED_POSTS_FILE = BASE_DIR / "assets/temp/used_posts.json"
BG_VIDEOS_JSON = BASE_DIR / "utils/background_videos.json"
BG_AUDIOS_JSON = BASE_DIR / "utils/background_audios.json"

state = {
    "running": False,
    "status": "IDLE",
    "process": None,
    "logs": deque(maxlen=400),
    "started_at": None,
}
state_lock = threading.Lock()


def append_log(line: str):
    with state_lock:
        timestamp = time.strftime("%H:%M:%S")
        state["logs"].append(f"[{timestamp}] {line}")


def load_bg_keys(json_path: Path):
    if not json_path.is_file():
        return []
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
        return [k for k in data.keys() if k != "__comment"]
    except Exception:
        return []


def load_config_dict() -> dict:
    if not CONFIG_PATH.is_file():
        return {}
    raw = CONFIG_PATH.read_text(encoding="utf-8")
    return dict(tomlkit.parse(raw)) if HAS_TOMLKIT else toml.loads(raw)


def update_config_settings(
    voice_choice: str,
    edge_voice: str,
    storymode: bool,
    theme: str,
    bg_video: str,
    bg_audio: str,
    bg_volume: float,
):
    if not CONFIG_PATH.is_file():
        return
    raw = CONFIG_PATH.read_text(encoding="utf-8")
    if HAS_TOMLKIT:
        doc = tomlkit.parse(raw)
        if "settings" not in doc:
            doc["settings"] = {}
        if "tts" not in doc["settings"]:
            doc["settings"]["tts"] = {}
        if "background" not in doc["settings"]:
            doc["settings"]["background"] = {}

        doc["settings"]["tts"]["voice_choice"] = voice_choice
        doc["settings"]["tts"]["edge_voice_name"] = edge_voice
        doc["settings"]["storymode"] = storymode
        doc["settings"]["theme"] = theme
        doc["settings"]["background"]["background_video"] = "" if bg_video == "random" else bg_video
        doc["settings"]["background"]["background_audio"] = "" if bg_audio == "random" else bg_audio
        doc["settings"]["background"]["background_audio_volume"] = round(float(bg_volume), 2)
        CONFIG_PATH.write_text(tomlkit.dumps(doc), encoding="utf-8")
    else:
        doc = toml.loads(raw)
        doc.setdefault("settings", {}).setdefault("tts", {})
        doc["settings"].setdefault("background", {})
        doc["settings"]["tts"]["voice_choice"] = voice_choice
        doc["settings"]["tts"]["edge_voice_name"] = edge_voice
        doc["settings"]["storymode"] = storymode
        doc["settings"]["theme"] = theme
        doc["settings"]["background"]["background_video"] = "" if bg_video == "random" else bg_video
        doc["settings"]["background"]["background_audio"] = "" if bg_audio == "random" else bg_audio
        doc["settings"]["background"]["background_audio_volume"] = round(float(bg_volume), 2)
        CONFIG_PATH.write_text(toml.dumps(doc), encoding="utf-8")


def _has_enough_cache(post_num: int) -> bool:
    if not CACHE_FILE.is_file():
        return False
    try:
        cache_data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if time.time() - cache_data.get("timestamp", 0) > 6 * 3600:
            return False
        used_ids = set()
        if USED_POSTS_FILE.is_file():
            used_ids = set(json.loads(USED_POSTS_FILE.read_text(encoding="utf-8")))
        valid_posts = [
            p for p in cache_data.get("posts", [])
            if p.get("parsedId", p.get("id")) not in used_ids
        ]
        return len(valid_posts) >= post_num
    except Exception:
        return False


def _run_pipeline_thread(post_num: int, post_per_com: int, qc_mode: str, use_cache: bool):
    try:
        if not use_cache and CACHE_FILE.is_file():
            CACHE_FILE.unlink()
            append_log("Cleared local cache for fresh Reddit scrape.")

        stdin_lines = [str(post_num), str(post_per_com)]
        if use_cache and _has_enough_cache(post_num):
            stdin_lines.append("y")
        stdin_lines.append(str(qc_mode))
        stdin_payload = "\n".join(stdin_lines) + "\n"

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        append_log(
            f"Launching Viral Factory | Posts: {post_num} | Per Sub: {post_per_com} | QC Mode: {qc_mode}"
        )

        proc = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "main.py")],
            cwd=str(BASE_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )

        with state_lock:
            state["process"] = proc
            state["status"] = "RUNNING"

        if proc.stdin:
            proc.stdin.write(stdin_payload)
            proc.stdin.flush()
            proc.stdin.close()

        assert proc.stdout is not None
        for line in iter(proc.stdout.readline, ""):
            clean = line.rstrip()
            if clean:
                append_log(clean)
                low = clean.lower()
                with state_lock:
                    if "scraping" in low or "zero-credit" in low:
                        state["status"] = "SCRAPING REDDIT"
                    elif "quality control" in low or "qc waterfall" in low:
                        state["status"] = "AI QUALITY CONTROL"
                    elif "hormozi" in low or "burning" in low:
                        state["status"] = "BURNING CAPTIONS"
                    elif "rendering video" in low or "chopping" in low:
                        state["status"] = "RENDERING VIDEO"

        exit_code = proc.wait()
        with state_lock:
            state["running"] = False
            state["process"] = None
            state["status"] = "COMPLETED" if exit_code == 0 else f"STOPPED (CODE {exit_code})"
        append_log(f"Pipeline finished with exit code {exit_code}.")

    except Exception as err:
        with state_lock:
            state["running"] = False
            state["process"] = None
            state["status"] = "ERROR"
        append_log(f"CRITICAL ERROR: {err}")


@app.route("/")
def index():
    return HTML_TEMPLATE


@app.route("/api/config", methods=["GET"])
def api_get_config():
    cfg = load_config_dict()
    settings_sec = cfg.get("settings", {})
    tts = settings_sec.get("tts", {})
    bg = settings_sec.get("background", {})
    return jsonify({
        "voice_choice": tts.get("voice_choice", "EdgeTTS"),
        "edge_voice_name": tts.get("edge_voice_name", "en-US-ChristopherNeural"),
        "storymode": bool(settings_sec.get("storymode", True)),
        "theme": settings_sec.get("theme", "dark"),
        "background_video": bg.get("background_video", "") or "random",
        "background_audio": bg.get("background_audio", "") or "random",
        "background_audio_volume": float(bg.get("background_audio_volume", 0.15)),
        "available_videos": load_bg_keys(BG_VIDEOS_JSON),
        "available_audios": load_bg_keys(BG_AUDIOS_JSON),
        "cache_available": CACHE_FILE.is_file(),
    })


@app.route("/api/start", methods=["POST"])
def api_start():
    with state_lock:
        if state["running"]:
            return jsonify({"ok": False, "error": "Pipeline is already running."}), 400
        state["running"] = True
        state["status"] = "INITIALIZING"
        state["started_at"] = time.time()
        state["logs"].clear()

    data = request.json or {}
    post_num = max(1, int(data.get("post_num", 5)))
    post_per_com = max(1, int(data.get("post_per_com", 2)))
    qc_mode = str(data.get("qc_mode", "1"))
    use_cache = bool(data.get("use_cache", True))
    voice_choice = str(data.get("voice_choice", "EdgeTTS"))
    edge_voice = str(data.get("edge_voice_name", "en-US-ChristopherNeural"))
    storymode = bool(data.get("storymode", True))
    theme = str(data.get("theme", "dark"))
    bg_video = str(data.get("background_video", "random"))
    bg_audio = str(data.get("background_audio", "random"))
    bg_volume = float(data.get("background_audio_volume", 0.15))

    try:
        update_config_settings(
            voice_choice, edge_voice, storymode, theme, bg_video, bg_audio, bg_volume
        )
    except Exception as err:
        append_log(f"Config update warning: {err}")

    t = threading.Thread(
        target=_run_pipeline_thread,
        args=(post_num, post_per_com, qc_mode, use_cache),
        daemon=True,
    )
    t.start()
    return jsonify({"ok": True})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    with state_lock:
        proc = state.get("process")
        if proc and proc.poll() is None:
            proc.terminate()
            state["status"] = "TERMINATING"
            append_log("User triggered Emergency Stop.")
            return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "No active process."})


@app.route("/api/status", methods=["GET"])
def api_status():
    with state_lock:
        elapsed = int(time.time() - state["started_at"]) if state["running"] and state["started_at"] else 0
        return jsonify({
            "running": state["running"],
            "status": state["status"],
            "elapsed": elapsed,
            "logs": list(state["logs"]),
        })


@app.route("/api/videos", methods=["GET"])
def api_videos():
    videos = []
    if RESULTS_DIR.is_dir():
        mp4s = sorted(RESULTS_DIR.rglob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        for mp4 in mp4s[:24]:
            rel = mp4.relative_to(RESULTS_DIR).as_posix()
            pack_path = mp4.with_name(f"{mp4.stem}_UPLOAD_PACK.txt")
            pack_text = pack_path.read_text(encoding="utf-8") if pack_path.is_file() else ""
            videos.append({
                "name": mp4.name,
                "rel_path": rel,
                "is_viral": mp4.stem.endswith("_VIRAL"),
                "size_mb": round(mp4.stat().st_size / (1024 * 1024), 2),
                "created": time.strftime("%d %b, %I:%M %p", time.localtime(mp4.stat().st_mtime)),
                "upload_pack": pack_text,
            })
    return jsonify({"videos": videos})


@app.route("/media/<path:filename>")
def serve_media(filename):
    return send_from_directory(str(RESULTS_DIR), filename)


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>VIRAL STUDIO // Command Center</title>
<style>
  :root {
    --bg: #05070e;
    --panel: rgba(13, 19, 34, 0.75);
    --border: rgba(0, 229, 255, 0.18);
    --cyan: #00e5ff;
    --violet: #8b5cf6;
    --green: #10b981;
    --red: #ef4444;
    --text: #e2e8f0;
    --muted: #94a3b8;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
    background: radial-gradient(circle at 15% 15%, #0c1733 0%, #05070e 55%, #020308 100%);
    color: var(--text);
    min-height: 100vh;
    overflow-x: hidden;
  }
  .grid-bg {
    position: fixed; inset: 0; pointer-events: none; z-index: 0;
    background-image:
      linear-gradient(rgba(0, 229, 255, 0.03) 1px, transparent 1px),
      linear-gradient(90deg, rgba(0, 229, 255, 0.03) 1px, transparent 1px);
    background-size: 42px 42px;
  }
  .container {
    position: relative; z-index: 1;
    max-width: 1400px; margin: 0 auto; padding: 24px;
  }
  header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 18px 24px; margin-bottom: 22px;
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 16px; backdrop-filter: blur(18px);
    box-shadow: 0 10px 40px rgba(0, 0, 0, 0.45);
  }
  .brand { display: flex; align-items: center; gap: 14px; }
  .orb {
    width: 38px; height: 38px; border-radius: 50%;
    background: radial-gradient(circle at 30% 30%, #fff, var(--cyan) 40%, var(--violet) 90%);
    box-shadow: 0 0 24px rgba(0, 229, 255, 0.7);
  }
  .brand h1 { font-size: 1.25rem; letter-spacing: 3px; font-weight: 800; color: #fff; }
  .brand span { font-size: 0.72rem; letter-spacing: 2px; color: var(--cyan); text-transform: uppercase; }
  .telemetry { display: flex; align-items: center; gap: 12px; }
  .pill {
    padding: 7px 14px; border-radius: 999px; font-size: 0.75rem; font-weight: 700;
    letter-spacing: 1.4px; border: 1px solid var(--border);
    background: rgba(0, 229, 255, 0.08); color: var(--cyan);
    display: flex; align-items: center; gap: 8px;
  }
  .dot {
    width: 8px; height: 8px; border-radius: 50%; background: var(--green);
    box-shadow: 0 0 10px var(--green);
  }
  .dot.running { background: var(--cyan); animation: pulse 1.2s infinite; }
  @keyframes pulse { 0%,100%{opacity:1;transform:scale(1);} 50%{opacity:.4;transform:scale(1.4);} }

  .main-grid {
    display: grid; grid-template-columns: 430px 1fr; gap: 22px; margin-bottom: 24px;
  }
  @media (max-width: 980px) { .main-grid { grid-template-columns: 1fr; } }

  .card {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 16px; padding: 22px; backdrop-filter: blur(18px);
    box-shadow: 0 12px 36px rgba(0, 0, 0, 0.4);
  }
  .card-title {
    font-size: 0.78rem; text-transform: uppercase; letter-spacing: 2.2px;
    color: var(--cyan); margin-bottom: 16px; font-weight: 700;
    display: flex; justify-content: space-between; align-items: center;
  }
  .two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .field { margin-bottom: 14px; }
  .field label {
    display: flex; justify-content: space-between; font-size: 0.78rem;
    color: var(--muted); margin-bottom: 6px; font-weight: 600;
  }
  .field label b { color: #fff; }
  input[type="range"] { width: 100%; accent-color: var(--cyan); cursor: pointer; }
  select {
    width: 100%; padding: 10px 12px; border-radius: 10px;
    background: rgba(5, 10, 22, 0.92); color: #fff;
    border: 1px solid rgba(0, 229, 255, 0.25); font-size: 0.84rem;
    outline: none;
  }
  select:focus { border-color: var(--cyan); box-shadow: 0 0 0 3px rgba(0,229,255,0.15); }

  .toggle-row {
    display: flex; align-items: center; justify-content: space-between;
    padding: 10px 13px; border-radius: 10px; margin-bottom: 10px;
    background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06);
    font-size: 0.82rem;
  }
  .toggle-row input { width: 17px; height: 17px; accent-color: var(--cyan); cursor: pointer; }

  .btn-group { display: flex; gap: 10px; margin-top: 14px; }
  button {
    border: none; border-radius: 11px; padding: 13px 18px;
    font-weight: 800; letter-spacing: 1.4px; text-transform: uppercase;
    font-size: 0.8rem; cursor: pointer; transition: all 0.2s ease;
  }
  .btn-launch {
    flex: 1; color: #020617;
    background: linear-gradient(135deg, var(--cyan), #38bdf8, var(--violet));
    box-shadow: 0 0 24px rgba(0, 229, 255, 0.35);
  }
  .btn-launch:hover:not(:disabled) { transform: translateY(-2px); box-shadow: 0 0 32px rgba(0, 229, 255, 0.6); }
  .btn-launch:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn-stop {
    background: rgba(239, 68, 68, 0.16); color: #fca5a5;
    border: 1px solid rgba(239, 68, 68, 0.4);
  }
  .btn-stop:hover:not(:disabled) { background: var(--red); color: #fff; }

  .terminal {
    background: #02050b; border: 1px solid rgba(0, 229, 255, 0.2);
    border-radius: 12px; padding: 16px; height: 615px; overflow-y: auto;
    font-family: 'Cascadia Code', 'Consolas', monospace; font-size: 0.8rem;
    line-height: 1.55; color: #a5f3fc;
    box-shadow: inset 0 0 30px rgba(0, 0, 0, 0.85);
  }
  .terminal .line { white-space: pre-wrap; word-break: break-word; margin-bottom: 3px; }
  .terminal .err { color: #f87171; }
  .terminal .ok { color: #34d399; }

  .vault-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 18px;
  }
  .vid-card {
    background: rgba(6, 11, 22, 0.85); border: 1px solid rgba(255,255,255,0.08);
    border-radius: 14px; overflow: hidden; display: flex; flex-direction: column;
  }
  .vid-card.viral { border-color: rgba(0, 229, 255, 0.4); }
  .vid-card video { width: 100%; height: 220px; background: #000; object-fit: contain; }
  .vid-body { padding: 14px; display: flex; flex-direction: column; gap: 8px; }
  .vid-name { font-size: 0.84rem; font-weight: 700; color: #fff; word-break: break-all; }
  .vid-meta { font-size: 0.72rem; color: var(--muted); display: flex; justify-content: space-between; }
  .badge {
    display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 0.68rem;
    font-weight: 800; background: rgba(0,229,255,0.16); color: var(--cyan); width: fit-content;
  }
  .vid-actions { display: flex; gap: 8px; margin-top: 4px; }
  .btn-mini {
    flex: 1; padding: 8px 10px; font-size: 0.72rem; border-radius: 8px;
    background: rgba(255,255,255,0.07); color: #fff; text-align: center;
    text-decoration: none; border: 1px solid rgba(255,255,255,0.1);
  }
  .btn-mini:hover { border-color: var(--cyan); color: var(--cyan); }
</style>
</head>
<body>
<div class="grid-bg"></div>
<div class="container">
  <header>
    <div class="brand">
      <div class="orb"></div>
      <div>
        <h1>VIRAL STUDIO PRIME</h1>
        <span>Zero-Credit Engine • AI Story Quality Review • Hormozi Captions</span>
      </div>
    </div>
    <div class="telemetry">
      <div class="pill"><div id="status-dot" class="dot"></div><span id="status-text">IDLE</span></div>
      <div class="pill" id="timer-pill">00:00</div>
    </div>
  </header>

  <div class="main-grid">
    <!-- CONTROLS PANEL -->
    <div class="card">
      <div class="card-title"><span>⚡ Video & Mission Controls</span><span>v4.1</span></div>

      <div class="field">
        <label>🎬 Video Style / Format</label>
        <select id="video-style">
          <option value="story" selected>📖 Story Narration (Full Post + Hormozi Captions)</option>
          <option value="comments">💬 Messages / Comments Mode (AskReddit Q&A)</option>
        </select>
      </div>

      <div class="two-col">
        <div class="field">
          <label>🎮 Background Video</label>
          <select id="bg-video">
            <option value="random">🎲 Random Background</option>
          </select>
        </div>
        <div class="field">
          <label>🎨 Reddit Card Theme</label>
          <select id="card-theme">
            <option value="dark">🌙 Dark Mode</option>
            <option value="light">☀️ Light Mode</option>
          </select>
        </div>
      </div>

      <div class="two-col">
        <div class="field">
          <label>🎵 Background Music</label>
          <select id="bg-audio">
            <option value="random">🎲 Random Music</option>
          </select>
        </div>
        <div class="field">
          <label>🔊 Music Volume <b id="bg-vol-val">15%</b></label>
          <input id="bg-volume" type="range" min="0" max="100" value="15" oninput="document.getElementById('bg-vol-val').innerText=this.value+'%'" />
        </div>
      </div>

      <div class="two-col">
        <div class="field">
          <label>Total Posts <b id="post-num-val">6</b></label>
          <input id="post-num" type="range" min="1" max="25" value="6" oninput="document.getElementById('post-num-val').innerText=this.value" />
        </div>
        <div class="field">
          <label>Per Subreddit <b id="post-sub-val">2</b></label>
          <input id="post-sub" type="range" min="1" max="10" value="2" oninput="document.getElementById('post-sub-val').innerText=this.value" />
        </div>
      </div>

      <div class="field">
        <label>🤖 Quality Control Engine</label>
        <select id="qc-mode">
          <option value="1" selected>🤖 AI Story Quality Review (Gemini + Groq)</option>
          <option value="2">📊 Classic Upvote Filter (90%+ / 200+)</option>
          <option value="3">⚡ No Filter (Render All)</option>
        </select>
      </div>

      <div class="two-col">
        <div class="field">
          <label>🎙️ Voice Provider</label>
          <select id="voice-choice">
            <option value="EdgeTTS">EdgeTTS (Free Pro)</option>
            <option value="ElevenLabs">ElevenLabs (Paid)</option>
            <option value="OpenAI">OpenAI TTS</option>
            <option value="TikTok">TikTok Voices</option>
          </select>
        </div>
        <div class="field">
          <label>🗣️ EdgeTTS Narrator</label>
          <select id="edge-voice">
            <option value="en-US-ChristopherNeural">Christopher (Viral)</option>
            <option value="en-US-AndrewNeural">Andrew (Natural)</option>
            <option value="en-GB-RyanNeural">Ryan (British)</option>
            <option value="en-US-EricNeural">Eric (Energetic)</option>
            <option value="en-US-AriaNeural">Aria (Female)</option>
          </select>
        </div>
      </div>

      <div class="toggle-row">
        <span>💾 Smart Local Cache (0 Credits)</span>
        <input id="use-cache" type="checkbox" checked />
      </div>

      <div class="btn-group">
        <button id="launch-btn" class="btn-launch" onclick="startFactory()">🚀 Launch Factory</button>
        <button id="stop-btn" class="btn-stop" onclick="stopFactory()" disabled>Stop</button>
      </div>
    </div>

    <!-- LIVE TERMINAL PANEL -->
    <div class="card">
      <div class="card-title">
        <span>🖥️ Live Telemetry Console</span>
        <span style="color:var(--muted);font-size:0.7rem;">AUTO-SYNC 1.2s</span>
      </div>
      <div id="terminal" class="terminal">
        <div class="line ok">[READY] Viral Studio Command Center online. Pick your background video, style & hit Launch Factory.</div>
      </div>
    </div>
  </div>

  <!-- VIRAL VAULT -->
  <div class="card">
    <div class="card-title">
      <span>🎬 Viral Vault (Generated Shorts & Upload Packs)</span>
      <button class="btn-mini" style="flex:0;padding:6px 14px;" onclick="loadVideos()">↻ Refresh</button>
    </div>
    <div id="vault" class="vault-grid"></div>
  </div>
</div>

<script>
  let wasRunning = false;

  function populateSelect(elId, items, selectedVal, randomLabel) {
    const sel = document.getElementById(elId);
    sel.innerHTML = `<option value="random">${randomLabel}</option>`;
    items.forEach(item => {
      const opt = document.createElement('option');
      opt.value = item;
      opt.textContent = item.replace(/[-_]/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
      sel.appendChild(opt);
    });
    sel.value = items.includes(selectedVal) ? selectedVal : 'random';
  }

  async function loadConfig() {
    const res = await fetch('/api/config');
    const cfg = await res.json();
    document.getElementById('voice-choice').value = cfg.voice_choice || 'EdgeTTS';
    document.getElementById('edge-voice').value = cfg.edge_voice_name || 'en-US-ChristopherNeural';
    document.getElementById('video-style').value = cfg.storymode ? 'story' : 'comments';
    document.getElementById('card-theme').value = cfg.theme || 'dark';

    const volPct = Math.round((cfg.background_audio_volume ?? 0.15) * 100);
    document.getElementById('bg-volume').value = volPct;
    document.getElementById('bg-vol-val').innerText = volPct + '%';

    populateSelect('bg-video', cfg.available_videos || [], cfg.background_video, '🎲 Random Background');
    populateSelect('bg-audio', cfg.available_audios || [], cfg.background_audio, '🎲 Random Music');
  }

  async function startFactory() {
    const payload = {
      post_num: parseInt(document.getElementById('post-num').value),
      post_per_com: parseInt(document.getElementById('post-sub').value),
      qc_mode: document.getElementById('qc-mode').value,
      voice_choice: document.getElementById('voice-choice').value,
      edge_voice_name: document.getElementById('edge-voice').value,
      storymode: document.getElementById('video-style').value === 'story',
      theme: document.getElementById('card-theme').value,
      background_video: document.getElementById('bg-video').value,
      background_audio: document.getElementById('bg-audio').value,
      background_audio_volume: parseInt(document.getElementById('bg-volume').value) / 100.0,
      use_cache: document.getElementById('use-cache').checked
    };
    const res = await fetch('/api/start', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!data.ok) alert(data.error);
    pollStatus();
  }

  async function stopFactory() {
    await fetch('/api/stop', { method: 'POST' });
    pollStatus();
  }

  function formatTime(sec) {
    const m = String(Math.floor(sec / 60)).padStart(2, '0');
    const s = String(sec % 60).padStart(2, '0');
    return `${m}:${s}`;
  }

  async function pollStatus() {
    const res = await fetch('/api/status');
    const data = await res.json();

    document.getElementById('status-text').innerText = data.status;
    document.getElementById('timer-pill').innerText = formatTime(data.elapsed);

    const dot = document.getElementById('status-dot');
    dot.classList.toggle('running', data.running);
    document.getElementById('launch-btn').disabled = data.running;
    document.getElementById('stop-btn').disabled = !data.running;

    if (data.logs.length > 0) {
      const term = document.getElementById('terminal');
      const atBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 60;
      term.innerHTML = data.logs.map(line => {
        const cls = /error|failed|critical/i.test(line) ? 'err' : (/ready|complete|success|approved|viral/i.test(line) ? 'ok' : '');
        const safe = line.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
        return `<div class="line ${cls}">${safe}</div>`;
      }).join('');
      if (atBottom) term.scrollTop = term.scrollHeight;
    }

    if (wasRunning && !data.running) {
      loadVideos();
    }
    wasRunning = data.running;
  }

  function copyPack(encoded) {
    const text = decodeURIComponent(encoded);
    navigator.clipboard.writeText(text).then(() => alert('Viral Upload Pack copied to clipboard!'));
  }

  async function loadVideos() {
    const res = await fetch('/api/videos');
    const data = await res.json();
    const vault = document.getElementById('vault');
    if (!data.videos.length) {
      vault.innerHTML = '<div style="color:var(--muted);font-size:0.85rem;">No videos generated yet. Hit Launch Factory to create your first viral batch!</div>';
      return;
    }
    vault.innerHTML = data.videos.map(v => `
      <div class="vid-card ${v.is_viral ? 'viral' : ''}">
        <video controls preload="metadata" src="/media/${encodeURI(v.rel_path)}"></video>
        <div class="vid-body">
          ${v.is_viral ? '<span class="badge">🔥 VIRAL MASTER</span>' : '<span class="badge" style="background:rgba(255,255,255,0.1);color:#ccc;">RAW BASE</span>'}
          <div class="vid-name">${v.name}</div>
          <div class="vid-meta"><span>${v.size_mb} MB</span><span>${v.created}</span></div>
          <div class="vid-actions">
            <a class="btn-mini" href="/media/${encodeURI(v.rel_path)}" download>⬇ Download</a>
            ${v.upload_pack ? `<button class="btn-mini" onclick="copyPack('${encodeURIComponent(v.upload_pack)}')">📋 Copy Pack</button>` : ''}
          </div>
        </div>
      </div>
    `).join('');
  }

  loadConfig();
  loadVideos();
  setInterval(pollStatus, 1200);
</script>
</body>
</html>
"""

if __name__ == "__main__":
    print("============================================================")
    print(" 🚀 VIRAL STUDIO PRIME GUI ONLINE -> http://127.0.0.1:5050")
    print("============================================================")
    threading.Timer(1.2, lambda: webbrowser.open("http://127.0.0.1:5050")).start()
    app.run(host="127.0.0.1", port=5050, debug=False, use_reloader=False)