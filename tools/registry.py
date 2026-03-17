"""
ARIA Tool Registry  (v2 — params-aware)
=======================================
FIXES in this version
---------------------
1. _get_ollama_model()  — auto-detects any available Ollama model instead of
   crashing on a hardcoded name that may not be installed.

2. _p(context, key, fallback)  — every tool now reads extracted params from
   context["params"] FIRST (set by IntentParser), then falls back to parsing
   raw user text.  This is what makes:
       "create a file in Documents named imptext"  → write_file(path=~/Documents/imptext.txt)
   instead of passing the raw sentence to write_file which then fails.

3. write_file    — uses context["params"]["path"] and context["params"]["content"]
4. list_directory — uses context["params"]["path"]
5. search_files  — uses context["params"]["query"]
6. draft_text    — uses context["params"]["prompt"] and context["params"]["quality"]
7. translate     — uses context["params"]["text"] and context["params"]["target_language"]
8. summarise     — uses context["params"]["text"] and context["params"]["length"]
9. run_shell     — uses shlex.split() instead of broken shell=False on a string
10. weather_fetch — uses context["params"]["city"]
11. stock_price  — uses context["params"]["symbol"]
12. calendar_add — uses context["params"]["title"] and context["params"]["datetime"]
13. add_expense  — uses context["params"]["amount"], ["merchant"], ["category"]

14. Added missing tools that were in the IntentParser catalogue but NOT in the
    registry (causing ToolNotFound errors):
    task_add, task_list, task_complete
    habit_log, habit_status
    focus_start, focus_stop
    daily_journal
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import shlex
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("aria.registry")

_PROJECT = Path(__file__).parent.parent
sys.path.insert(0, str(_PROJECT))

from security.dry_run      import guard
from security.privacy_guard import guard as privacy_guard


# ─── Helper: extract a param value from context["params"] or fall back ────────
def _p(context: dict, key: str, fallback: str = "") -> str:
    """
    Pull a value from the params dict that IntentParser populated.
    Falls back to `fallback` if not present.
    This is the single change that makes the whole param-extraction pipeline work.
    """
    return str(context.get("params", {}).get(key) or fallback)


# ─── Ollama model auto-detection ─────────────────────────────────────────────
_cached_ollama_model: str | None = None

def _get_ollama_model() -> str:
    """
    Find the best available Ollama model without crashing on missing models.
    Caches result for the session.
    """
    global _cached_ollama_model
    if _cached_ollama_model:
        return _cached_ollama_model

    preferred = [
        "qwen2.5",
        "mistral",
        "llama3",
        "gemma",
        "phi",
        "deepseek",
    ]
    try:
        import ollama as _o
        available  = _o.list()
        model_names = [m["name"] for m in available.get("models", [])]
        if not model_names:
            logger.warning("No Ollama models installed. Run: ollama pull qwen2.5")
            return None   # no models — caller will use Claude fallback

        for pref in preferred:
            for name in model_names:
                if pref in name.lower():
                    logger.info("Ollama model selected: %s", name)
                    _cached_ollama_model = name
                    return name
        # Use whatever is first
        _cached_ollama_model = model_names[0]
        logger.info("Ollama using first available model: %s", _cached_ollama_model)
        return _cached_ollama_model
    except Exception as exc:
        logger.debug("Could not list Ollama models: %s", exc)
        return None   # Ollama not running — caller will use Claude fallback


# ═════════════════════════════════════════════════════════════════════════════
# INTERNAL LLM HELPERS
# ═════════════════════════════════════════════════════════════════════════════

def _call_ollama(prompt: str, system: str = "", model: str = "") -> str:
    """Call Ollama with auto-detected model. Returns None-like string if unavailable."""
    model = model or _get_ollama_model()
    if not model:
        return ""   # signal to caller: no Ollama available, try Claude
    try:
        import ollama as _ollama
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        resp = _ollama.chat(model=model, messages=messages, options={"temperature": 0.7})
        return resp["message"]["content"].strip()
    except ImportError:
        return "(ollama library not installed — run: pip install ollama)"
    except Exception as exc:
        return f"(Ollama error: {exc} — is Ollama running? Run: ollama serve)"


def _call_claude(prompt: str, model: str = "claude-haiku-4-5", system: str = "") -> str:
    """
    Call Claude API (primary when key is set) or Ollama (fallback).
    With Claude API key → always uses Claude first.
    Without key → falls back to Ollama.
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()

    # ── Try Claude first if key is available ──────────────────────────────────
    if api_key and api_key not in ("your-key-here", ""):
        safe, reason = privacy_guard.check_payload(prompt)
        if not safe:
            raise PermissionError(f"Privacy guard blocked API call: {reason}")

        if guard.api_call(f"{model}: {prompt[:60]}", "claude_call"):
            return f"[DRY RUN] Would call {model} with: {prompt[:80]}..."

        try:
            import anthropic
            client = anthropic.Anthropic(api_key=api_key)
            kwargs: dict = {
                "model": model, "max_tokens": 1024,
                "messages": [{"role": "user", "content": prompt}],
            }
            if system:
                kwargs["system"] = system
            msg = client.messages.create(**kwargs)
            return msg.content[0].text.strip()
        except ImportError:
            logger.warning("anthropic library not installed — pip install anthropic")
        except Exception as exc:
            logger.warning("Claude API error (%s): %s — trying Ollama", model, exc)

    # ── Fallback: Ollama ──────────────────────────────────────────────────────
    result = _call_ollama(prompt, system=system)
    if result and not result.startswith("(Ollama error"):
        return result

    # ── Both unavailable ──────────────────────────────────────────────────────
    if not api_key or api_key in ("your-key-here", ""):
        return "(No AI available: set ANTHROPIC_API_KEY in .env, or run: ollama serve)"
    return "(Both Claude API and Ollama unavailable. Check your API key and Ollama.)"


# ═════════════════════════════════════════════════════════════════════════════
# UTILITIES
# ═════════════════════════════════════════════════════════════════════════════

def get_time(input_text: str = "", **kwargs) -> str:
    """Return the current date and time."""
    now = datetime.datetime.now()
    return now.strftime("Today is %A, %d %B %Y. Current time: %I:%M %p")


def notify_desktop(input_text: str, **kwargs) -> str:
    """Show a desktop notification."""
    context = kwargs.get("context", {})
    message = _p(context, "message", input_text) or input_text

    if guard.shell(f"notify-send '{message[:80]}'", "notify_desktop"):
        return f"[DRY RUN] Would notify: {message[:80]}"
    try:
        subprocess.run(["notify-send", "ARIA", message[:200]], timeout=5, check=False)
        return f"Notification sent: {message[:80]}"
    except FileNotFoundError:
        return f"notify-send not installed. Message: {message}"
    except Exception as exc:
        return f"Notification failed: {exc}"


def lock_screen(input_text: str = "", **kwargs) -> str:
    """Lock the Ubuntu screen session."""
    if guard.shell("gnome-screensaver-command -l", "lock_screen"):
        return "[DRY RUN] Would lock screen"
    try:
        subprocess.run(["gnome-screensaver-command", "-l"], timeout=5, check=False)
        return "Screen locked."
    except Exception:
        try:
            subprocess.run(["xdg-screensaver", "lock"], timeout=5, check=False)
            return "Screen locked."
        except Exception as exc:
            return f"Could not lock screen: {exc}"


def system_stats(input_text: str = "", **kwargs) -> str:
    """Return CPU, RAM, disk, battery, and temperature stats."""
    try:
        import psutil
        cpu  = psutil.cpu_percent(interval=1)
        ram  = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        batt = psutil.sensors_battery()

        lines = [
            f"CPU usage    : {cpu:.1f}%",
            f"RAM          : {ram.percent:.1f}% used  ({ram.used // 1024**3:.1f} GB / {ram.total // 1024**3:.1f} GB)",
            f"Disk         : {disk.percent:.1f}% used  ({disk.used // 1024**3:.1f} GB / {disk.total // 1024**3:.1f} GB)",
        ]
        if batt:
            plugged = "plugged in" if batt.power_plugged else "on battery"
            lines.append(f"Battery      : {batt.percent:.0f}%  ({plugged})")
        try:
            temps = psutil.sensors_temperatures()
            if "coretemp" in temps:
                avg_temp = sum(t.current for t in temps["coretemp"]) / len(temps["coretemp"])
                lines.append(f"CPU temp     : {avg_temp:.1f}°C")
        except Exception:
            pass
        return "\n".join(lines)
    except ImportError:
        return "psutil not installed. Run: pip install psutil"


def launch_app(input_text: str, **kwargs) -> str:
    """Open an application by name."""
    context = kwargs.get("context", {})
    app_lower = (_p(context, "app_name", input_text) or input_text).strip().lower()

    app_map = {
        "browser": "firefox", "firefox": "firefox", "chrome": "google-chrome",
        "editor": "code", "vs code": "code", "vscode": "code", "code": "code",
        "files": "nautilus", "file manager": "nautilus", "nautilus": "nautilus",
        "terminal": "gnome-terminal", "calculator": "gnome-calculator",
        "settings": "gnome-control-center",
    }
    cmd = app_map.get(app_lower, app_lower)
    if guard.shell(f"{cmd} &", "launch_app"):
        return f"[DRY RUN] Would launch: {cmd}"
    try:
        subprocess.Popen([cmd], start_new_session=True)
        return f"Launched: {cmd}"
    except FileNotFoundError:
        return f"App not found: {cmd}"
    except Exception as exc:
        return f"Could not launch {cmd}: {exc}"


def set_volume(input_text: str, **kwargs) -> str:
    """Set system volume. input_text or params['level']: 0-100 / 'mute' / 'unmute'"""
    context = kwargs.get("context", {})
    txt = (_p(context, "level", input_text) or input_text).strip().lower()

    if txt in ("mute", "mute audio", "silence"):
        cmd  = ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"]
        desc = "mute audio"
    elif txt in ("unmute", "unmute audio"):
        cmd  = ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"]
        desc = "unmute audio"
    else:
        import re
        nums  = re.findall(r"\d+", txt)
        level = max(0, min(100, int(nums[0]))) if nums else 50
        cmd   = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{level}%"]
        desc  = f"set volume to {level}%"

    if guard.shell(" ".join(cmd), "set_volume"):
        return f"[DRY RUN] Would: {desc}"
    try:
        subprocess.run(cmd, timeout=5, check=False)
        return f"Audio: {desc}"
    except Exception as exc:
        return f"Volume control failed: {exc}"


def run_shell(input_text: str, **kwargs) -> str:
    """
    Run a whitelisted shell command.
    Uses shlex.split() so shell=False works correctly with quoted arguments.
    """
    from security.command_whitelist import whitelist
    from security.audit_logger import audit

    context = kwargs.get("context", {})
    cmd = _p(context, "command", input_text).strip() or input_text.strip()

    ok, reason = whitelist.check_command(cmd)
    if not ok:
        raise PermissionError(f"Command blocked: {reason}")

    if guard.shell(cmd, "run_shell"):
        return f"[DRY RUN] Would run: {cmd}"

    t0 = time.monotonic()
    try:
        # shlex.split handles quoted args correctly; shell=False is safe
        cmd_parts = shlex.split(cmd)
        result = subprocess.run(
            cmd_parts, shell=False, capture_output=True, text=True,
            timeout=30, cwd=str(Path.home()),
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        output = result.stdout.strip() or result.stderr.strip() or "(no output)"
        audit.log("run_shell", cmd[:80], output[:80], "none", duration_ms)
        return output
    except subprocess.TimeoutExpired:
        return f"Command timed out after 30s: {cmd}"
    except Exception as exc:
        return f"Command failed: {exc}"


# ═════════════════════════════════════════════════════════════════════════════
# FILE TOOLS
# ═════════════════════════════════════════════════════════════════════════════

def read_file(input_text: str, **kwargs) -> str:
    """Read a file and return its contents."""
    context = kwargs.get("context", {})
    path_str = _p(context, "path", input_text).strip() or input_text.strip()
    path = Path(os.path.expanduser(path_str))

    safe, reason = privacy_guard.check_file_path(path)
    if not safe:
        raise PermissionError(f"File blocked by privacy guard: {reason}")

    if not path.exists():
        return f"File not found: {path}"

    suffix = path.suffix.lower()
    try:
        if suffix == ".pdf":
            try:
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    text = "\n\n".join(p.extract_text() or "" for p in pdf.pages[:10])
                return text[:8000] or "(PDF had no extractable text)"
            except ImportError:
                return "pdfplumber not installed. Run: pip install pdfplumber"
        else:
            content = path.read_text(encoding="utf-8", errors="replace")
            return content[:8000]
    except PermissionError:
        return f"Permission denied: {path}"
    except Exception as exc:
        return f"Could not read {path}: {exc}"


def write_file(input_text: str, **kwargs) -> str:
    """
    Create or write a file.
    FIX: reads path and content from context["params"] set by IntentParser.
    This makes "create a file named imptext in Documents" actually work.
    """
    context = kwargs.get("context", {})

    # Priority 1: structured params from IntentParser (most reliable)
    if _p(context, "path"):
        path    = Path(os.path.expanduser(_p(context, "path")))
        content = _p(context, "content", "")

    # Priority 2: old "PATH\n---\nCONTENT" format
    elif "\n---\n" in input_text:
        parts   = input_text.split("\n---\n", 1)
        path    = Path(os.path.expanduser(parts[0].strip()))
        content = parts[1] if len(parts) > 1 else ""

    # Priority 3: explicit output_path in context
    elif "output_path" in context:
        path    = Path(os.path.expanduser(context["output_path"]))
        content = input_text

    else:
        return (
            "write_file needs a file path. "
            "Try: 'create a file named notes.txt in Documents with content Hello'"
        )

    if guard.file_write(str(path), content[:60], "write_file"):
        return f"[DRY RUN] Would write {len(content)} chars to {path}"

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

        # Audit log
        try:
            from security.audit_logger import audit
            audit.log("write_file", str(path), f"{len(content)} chars written", "none", 0)
        except Exception:
            pass

        size = path.stat().st_size
        verb = "Created" if content == "" else "Written"
        return f"{verb}: {path}  ({size} bytes)"
    except PermissionError:
        return f"Permission denied: {path}"
    except Exception as exc:
        return f"Could not write {path}: {exc}"


def search_files(input_text: str, **kwargs) -> str:
    """Search for files by name pattern."""
    context = kwargs.get("context", {})
    query   = (_p(context, "query", input_text) or input_text).strip().lower()
    folder  = Path.home()
    matches = []
    skip_dirs = {".git", "__pycache__", ".venv", "venv", "node_modules", ".cache"}

    try:
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for fname in files:
                if query in fname.lower():
                    full_path = Path(root) / fname
                    size_kb = full_path.stat().st_size // 1024
                    matches.append(f"{full_path}  ({size_kb} KB)")
            if len(matches) >= 20:
                break
    except PermissionError:
        pass

    if not matches:
        return f"No files found matching '{query}'"
    return f"Found {len(matches)} file(s) matching '{query}':\n" + "\n".join(matches[:20])


def list_directory(input_text: str, **kwargs) -> str:
    """
    List files in a directory.
    FIX: reads path from context["params"]["path"] first.
    """
    context    = kwargs.get("context", {})
    folder_str = _p(context, "path", "") or input_text.strip() or "~/Downloads"
    folder     = Path(os.path.expanduser(folder_str))

    if not folder.exists():
        # Try home subdirectory guessing
        home_sub = Path.home() / folder_str.lstrip("~/")
        if home_sub.exists():
            folder = home_sub
        else:
            return f"Folder not found: {folder}"

    items = []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        for entry in entries[:30]:
            stat    = entry.stat()
            size_kb = stat.st_size // 1024
            mtime   = datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%d %b %Y")
            kind    = "[DIR] " if entry.is_dir() else ""
            items.append(f"{kind}{entry.name:<40} {size_kb:>6} KB  {mtime}")
    except PermissionError:
        return f"Permission denied: {folder}"

    if not items:
        return f"Empty folder: {folder}"
    return f"Contents of {folder} ({len(items)} items):\n" + "\n".join(items)


def ocr_image(input_text: str, **kwargs) -> str:
    """Extract text from an image file using Tesseract OCR."""
    context  = kwargs.get("context", {})
    path_str = _p(context, "path", input_text) or input_text
    path = Path(os.path.expanduser(path_str.strip()))
    if not path.exists():
        return f"Image not found: {path}"
    try:
        import pytesseract
        from PIL import Image
        text = pytesseract.image_to_string(Image.open(path))
        return text.strip() or "(no text detected in image)"
    except ImportError:
        return "pytesseract or Pillow not installed. Run: pip install pytesseract pillow"
    except Exception as exc:
        return f"OCR failed: {exc}"


def pdf_extract(input_text: str, **kwargs) -> str:
    """Extract text from a PDF file."""
    return read_file(input_text, **kwargs)


def find_duplicates(input_text: str, **kwargs) -> str:
    """Find duplicate files in a folder."""
    import hashlib
    context    = kwargs.get("context", {})
    folder_str = _p(context, "path", input_text) or input_text or "~/Downloads"
    folder     = Path(os.path.expanduser(folder_str.strip()))
    if not folder.exists():
        return f"Folder not found: {folder}"
    hashes: dict[str, list[str]] = {}
    for fpath in folder.rglob("*"):
        if fpath.is_file():
            try:
                h = hashlib.md5(fpath.read_bytes()).hexdigest()
                hashes.setdefault(h, []).append(str(fpath))
            except Exception:
                pass
    dupes = {h: paths for h, paths in hashes.items() if len(paths) > 1}
    if not dupes:
        return f"No duplicate files found in {folder}"
    lines = [f"Found {len(dupes)} group(s) of duplicates in {folder}:\n"]
    for paths in list(dupes.values())[:10]:
        lines.append("  Duplicate group:")
        for p in paths:
            size = Path(p).stat().st_size // 1024
            lines.append(f"    {p}  ({size} KB)")
    return "\n".join(lines)


def organise_folder(input_text: str, **kwargs) -> str:
    """Auto-organise a folder by file type."""
    context    = kwargs.get("context", {})
    folder_str = _p(context, "path", input_text) or input_text or "~/Downloads"
    folder     = Path(os.path.expanduser(folder_str.strip()))
    if not folder.exists():
        return f"Folder not found: {folder}"
    categories = {
        "Images":    [".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp"],
        "Videos":    [".mp4", ".mkv", ".avi", ".mov", ".wmv"],
        "Documents": [".pdf", ".docx", ".doc", ".txt", ".md", ".xlsx", ".pptx"],
        "Code":      [".py", ".js", ".ts", ".html", ".css", ".json", ".yaml", ".sh"],
        "Audio":     [".mp3", ".wav", ".flac", ".aac"],
        "Archives":  [".zip", ".tar", ".gz", ".rar", ".7z"],
    }
    plan_lines = []
    for fpath in folder.iterdir():
        if fpath.is_file():
            for cat, exts in categories.items():
                if fpath.suffix.lower() in exts:
                    plan_lines.append(f"  {fpath.name} → {cat}/")
                    break
    if not plan_lines:
        return f"Nothing to organise in {folder}"
    preview = "\n".join(plan_lines[:15])
    if guard.file_write(str(folder), f"organise {len(plan_lines)} files", "organise_folder"):
        return f"[DRY RUN] Would move {len(plan_lines)} files:\n{preview}"
    import shutil
    moved = 0
    for fpath in folder.iterdir():
        if fpath.is_file():
            for cat, exts in categories.items():
                if fpath.suffix.lower() in exts:
                    dest_dir = folder / cat
                    dest_dir.mkdir(exist_ok=True)
                    shutil.move(str(fpath), str(dest_dir / fpath.name))
                    moved += 1
                    break
    return f"Organised {moved} files into category folders in {folder}"


# ═════════════════════════════════════════════════════════════════════════════
# WEB TOOLS
# ═════════════════════════════════════════════════════════════════════════════

def search_web(input_text: str, **kwargs) -> str:
    """Search the web using DuckDuckGo (no API key needed)."""
    context = kwargs.get("context", {})
    query   = (_p(context, "query", input_text) or input_text).strip()
    if not query:
        return "Please provide a search query."

    safe, reason = privacy_guard.check_payload(query)
    if not safe:
        raise PermissionError(f"Privacy guard blocked search query: {reason}")

    try:
        from duckduckgo_search import DDGS
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=5))
        if not results:
            return f"No results found for: {query}"
        lines = [f"Search results for: {query}\n"]
        for i, r in enumerate(results, 1):
            lines.append(f"{i}. {r.get('title','')}")
            lines.append(f"   {r.get('href','')}")
            lines.append(f"   {r.get('body','')[:200]}")
            lines.append("")
        return "\n".join(lines)
    except ImportError:
        return "duckduckgo-search not installed. Run: pip install duckduckgo-search"
    except Exception as exc:
        return f"Search failed: {exc}"


def scrape_page(input_text: str, **kwargs) -> str:
    """Fetch a URL and return clean text content."""
    context = kwargs.get("context", {})
    url     = (_p(context, "url", input_text) or input_text).strip()
    if not url.startswith(("http://", "https://")):
        import re
        urls = re.findall(r"https?://[^\s]+", url)
        if urls:
            url = urls[0]
        else:
            return f"Not a valid URL: {url}"
    try:
        import requests
        from bs4 import BeautifulSoup
        headers = {"User-Agent": "Mozilla/5.0 (compatible; ARIA/1.0)"}
        resp    = requests.get(url, headers=headers, timeout=15)
        soup    = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
            tag.decompose()
        paragraphs = [p.get_text(strip=True) for p in soup.find_all("p") if len(p.get_text(strip=True)) > 50]
        text = "\n\n".join(paragraphs[:30])
        return text[:5000] or "(no readable content)"
    except ImportError:
        return "requests or beautifulsoup4 not installed. Run: pip install requests beautifulsoup4"
    except Exception as exc:
        return f"Could not scrape {url}: {exc}"


def research_pipeline(input_text: str, **kwargs) -> str:
    """Full research: search + scrape + summarise."""
    context  = kwargs.get("context", {})
    question = (_p(context, "query", input_text) or input_text).strip()

    search_output = search_web(question)
    if "not installed" in search_output or "failed" in search_output.lower():
        return search_output

    import re
    urls  = re.findall(r"https?://[^\s]+", search_output)[:3]
    texts = []
    for url in urls:
        text = scrape_page(url)
        if text and "not installed" not in text:
            texts.append(text[:1500])

    combined = "\n\n---\n\n".join(texts) if texts else search_output
    synthesis_input = f"Question: {question}\n\nSources:\n{combined[:4000]}"
    return summarise(synthesis_input, context={"params": {"length": "paragraph"}})


def youtube_transcript(input_text: str, **kwargs) -> str:
    """Fetch transcript from a YouTube video."""
    context = kwargs.get("context", {})
    url     = (_p(context, "url", input_text) or input_text).strip()
    import re
    patterns = [
        r"v=([A-Za-z0-9_-]{11})",
        r"youtu\.be/([A-Za-z0-9_-]{11})",
        r"^([A-Za-z0-9_-]{11})$",
    ]
    video_id = None
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            video_id = m.group(1)
            break
    if not video_id:
        return f"Could not extract video ID from: {url}"
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        transcript = YouTubeTranscriptApi.get_transcript(video_id)
        text = " ".join(entry["text"] for entry in transcript)
        return text[:8000]
    except ImportError:
        return "youtube-transcript-api not installed. Run: pip install youtube-transcript-api"
    except Exception as exc:
        return f"Could not get transcript: {exc}"


def fetch_rss_news(input_text: str = "", **kwargs) -> str:
    """Fetch top news headlines from RSS feeds."""
    feeds = {
        "The Hindu":  "https://www.thehindu.com/news/national/feeder/default.rss",
        "HackerNews": "https://news.ycombinator.com/rss",
        "BBC World":  "https://feeds.bbci.co.uk/news/world/rss.xml",
    }
    try:
        import feedparser
        lines = []
        for name, url in feeds.items():
            feed  = feedparser.parse(url)
            items = feed.entries[:3]
            if items:
                lines.append(f"\n{name}:")
                for entry in items:
                    lines.append(f"  • {entry.title}")
        return "\n".join(lines) or "No news fetched."
    except ImportError:
        return "feedparser not installed. Run: pip install feedparser"
    except Exception as exc:
        return f"RSS fetch failed: {exc}"


def google_trends(input_text: str, **kwargs) -> str:
    """Get Google Trends data for a keyword in India."""
    context = kwargs.get("context", {})
    keyword = (_p(context, "query", input_text) or input_text).strip()
    try:
        from pytrends.request import TrendReq
        pt = TrendReq(hl="en-IN", tz=330)
        pt.build_payload([keyword], timeframe="today 3-m", geo="IN")
        data = pt.interest_over_time()
        if data.empty:
            return f"No trend data found for: {keyword}"
        avg_score = data[keyword].mean()
        peak      = data[keyword].max()
        return (
            f"Google Trends for '{keyword}' in India (last 3 months):\n"
            f"  Average interest score : {avg_score:.1f}/100\n"
            f"  Peak score             : {peak:.1f}/100\n"
            f"  Interpretation         : {'High' if avg_score > 60 else 'Moderate' if avg_score > 30 else 'Low'} interest"
        )
    except ImportError:
        return "pytrends not installed. Run: pip install pytrends"
    except Exception as exc:
        return f"Google Trends failed: {exc}"


# ═════════════════════════════════════════════════════════════════════════════
# CONTENT TOOLS
# ═════════════════════════════════════════════════════════════════════════════

def draft_text(input_text: str, **kwargs) -> str:
    """
    Draft text content using the appropriate model.
    FIX: reads prompt and quality from context["params"].
    quality: 'fast' (Ollama), 'good' (Haiku), 'best' (Sonnet)
    """
    context = kwargs.get("context", {})
    quality = _p(context, "quality", "") or context.get("quality", "fast")
    prompt  = _p(context, "prompt", "") or input_text

    if quality in ("fast", ""):
        system = "You are a helpful assistant. Be concise and clear."
        return _call_ollama(prompt, system=system)
    elif quality == "good":
        return _call_claude(prompt, model="claude-haiku-4-5")
    else:
        return _call_claude(prompt, model="claude-sonnet-4-5")


def summarise(input_text: str, **kwargs) -> str:
    """
    Summarise text.
    FIX: reads text and length from context["params"].
    length: 'tweet', 'paragraph', 'page'
    """
    context = kwargs.get("context", {})
    length  = _p(context, "length", "") or context.get("length", "paragraph")
    text    = _p(context, "text", "") or input_text

    length_instructions = {
        "tweet":     "Summarise in under 280 characters.",
        "paragraph": "Summarise in 2–3 sentences (about 100 words).",
        "page":      "Summarise in 3–5 paragraphs (about 500 words).",
    }
    instruction = length_instructions.get(length, length_instructions["paragraph"])
    prompt = f"{instruction}\n\nText to summarise:\n{text[:4000]}"
    return _call_ollama(prompt)


def translate(input_text: str, **kwargs) -> str:
    """
    Translate text.
    FIX: reads text and target_language from context["params"].
    """
    context  = kwargs.get("context", {})
    target   = _p(context, "target_language", "") or "English"
    text     = _p(context, "text", "") or input_text

    # Also try to detect from raw input text
    lower = text.lower()
    if "in telugu" in lower or "to telugu" in lower:
        target = "Telugu"
        text   = text.replace("in telugu","").replace("to telugu","").strip()
    elif "in hindi" in lower or "to hindi" in lower:
        target = "Hindi"
        text   = text.replace("in hindi","").replace("to hindi","").strip()
    elif "in english" in lower or "to english" in lower:
        target = "English"
        text   = text.replace("in english","").replace("to english","").strip()

    prompt = f"Translate the following text to {target}. Return only the translation:\n\n{text}"
    return _call_ollama(prompt)


def fix_grammar(input_text: str, **kwargs) -> str:
    """Fix grammar and spelling errors in text."""
    context = kwargs.get("context", {})
    text    = _p(context, "text", "") or input_text
    prompt  = (
        "Fix any grammar, spelling, and punctuation errors in the following text. "
        "Return ONLY the corrected text, no explanation:\n\n" + text
    )
    return _call_ollama(prompt)


def extract_key_points(input_text: str, **kwargs) -> str:
    """Extract key points from text as a numbered list."""
    context = kwargs.get("context", {})
    text    = _p(context, "text", "") or input_text
    prompt  = (
        "Extract the 5 most important key points from the following text. "
        "Return as a numbered list. Be concise:\n\n" + text[:4000]
    )
    return _call_ollama(prompt)


def debug_code(input_text: str, **kwargs) -> str:
    """Debug Python code error. params: error (message), code (snippet)."""
    context = kwargs.get("context", {})
    error   = _p(context, "error", "") or input_text
    code    = _p(context, "code", "")

    safe, reason = privacy_guard.check_payload(error + code)
    if not safe:
        raise PermissionError(f"Privacy guard: {reason}")

    prompt = (
        "You are an expert Python debugger.\n"
        f"Error message:\n{error}\n\n"
        + (f"Code:\n{code}\n\n" if code else "")
        + "Provide: 1) Root cause 2) The fix 3) Brief explanation"
    )
    return _call_claude(prompt, model="claude-sonnet-4-5")


def explain_code(input_text: str, **kwargs) -> str:
    """Explain what code does in plain language."""
    context = kwargs.get("context", {})
    code    = _p(context, "code", "") or input_text

    safe, reason = privacy_guard.check_payload(code)
    if not safe:
        raise PermissionError(f"Privacy guard: {reason}")

    prompt = "Explain what this code does in simple, clear language:\n\n" + code
    return _call_claude(prompt, model="claude-haiku-4-5")


def write_function(input_text: str, **kwargs) -> str:
    """Write a Python function based on a description."""
    context = kwargs.get("context", {})
    desc    = _p(context, "description", "") or input_text

    safe, reason = privacy_guard.check_payload(desc)
    if not safe:
        raise PermissionError(f"Privacy guard: {reason}")

    prompt = (
        "Write a Python function based on this description. "
        "Include: proper type hints, docstring, and handle edge cases.\n\n" + desc
    )
    return _call_claude(prompt, model="claude-sonnet-4-5")


# ═════════════════════════════════════════════════════════════════════════════
# CALENDAR TOOLS
# ═════════════════════════════════════════════════════════════════════════════

def calendar_add(input_text: str, **kwargs) -> str:
    """Add an event to the calendar."""
    context   = kwargs.get("context", {})
    title_raw = _p(context, "title", "")
    dt_raw    = _p(context, "datetime", "")

    try:
        import icalendar
        from dateutil import parser as dateparser
        import uuid

        cal_path = Path.home() / "aria-agents" / "data" / "aria.ics"
        cal_path.parent.mkdir(parents=True, exist_ok=True)

        if cal_path.exists():
            cal = icalendar.Calendar.from_ical(cal_path.read_bytes())
        else:
            cal = icalendar.Calendar()
            cal.add("prodid", "-//ARIA//EN")
            cal.add("version", "2.0")

        # Parse using LLM if params not pre-extracted
        if not title_raw or not dt_raw:
            date_prompt = (
                f"Extract the event title and date/time from this text. "
                f"Return JSON: {{\"title\": \"...\", \"datetime\": \"YYYY-MM-DD HH:MM\"}}. "
                f"Today is {datetime.date.today()}. Text: {input_text}"
            )
            date_json_str = _call_ollama(date_prompt)
            try:
                import re as _re
                m    = _re.search(r"\{.*\}", date_json_str, _re.DOTALL)
                data = json.loads(m.group()) if m else {}
                title_raw = title_raw or data.get("title", input_text[:50])
                dt_raw    = dt_raw    or data.get("datetime", "")
            except Exception:
                pass

        title    = title_raw or input_text[:50]
        try:
            event_dt = dateparser.parse(dt_raw) if dt_raw else datetime.datetime.now() + datetime.timedelta(hours=1)
        except Exception:
            event_dt = datetime.datetime.now() + datetime.timedelta(hours=1)

        event = icalendar.Event()
        event.add("summary", title)
        event.add("dtstart", event_dt)
        event.add("dtend",   event_dt + datetime.timedelta(hours=1))
        event.add("uid",     str(uuid.uuid4()))
        cal.add_component(event)

        if guard.file_write(str(cal_path), "calendar event", "calendar_add"):
            return f"[DRY RUN] Would add event: '{title}' on {event_dt.strftime('%d %b %Y at %H:%M')}"

        cal_path.write_bytes(cal.to_ical())
        return f"Event added: '{title}' on {event_dt.strftime('%A, %d %B %Y at %H:%M')}"

    except ImportError as exc:
        return f"Missing library: {exc}. Run: pip install icalendar python-dateutil"
    except Exception as exc:
        return f"Could not add event: {exc}"


def calendar_list(input_text: str = "", **kwargs) -> str:
    """List upcoming calendar events."""
    try:
        import icalendar
        cal_path = Path.home() / "aria-agents" / "data" / "aria.ics"
        if not cal_path.exists():
            return "No calendar file found. Add an event first with: 'remind me about...'"

        cal    = icalendar.Calendar.from_ical(cal_path.read_bytes())
        now    = datetime.datetime.now()
        events = []

        for component in cal.walk():
            if component.name == "VEVENT":
                dtstart = component.get("dtstart")
                if dtstart:
                    dt = dtstart.dt
                    if isinstance(dt, datetime.date) and not isinstance(dt, datetime.datetime):
                        dt = datetime.datetime.combine(dt, datetime.time())
                    if dt >= now:
                        events.append((dt, str(component.get("summary", "No title"))))

        events.sort(key=lambda x: x[0])
        if not events:
            return "No upcoming events in your calendar."

        lines = ["Upcoming events:"]
        for dt, title in events[:10]:
            lines.append(f"  {dt.strftime('%a %d %b %Y %H:%M')}  —  {title}")
        return "\n".join(lines)

    except ImportError:
        return "icalendar not installed. Run: pip install icalendar"
    except Exception as exc:
        return f"Could not read calendar: {exc}"


def extract_deadline(input_text: str, **kwargs) -> str:
    """Extract dates and deadlines from text."""
    context = kwargs.get("context", {})
    text    = _p(context, "text", "") or input_text
    prompt  = (
        "Extract all dates and deadlines from the following text. "
        "For each, state: what it is and when it is. "
        "Format as a clear list:\n\n" + text[:3000]
    )
    return _call_ollama(prompt)


# ═════════════════════════════════════════════════════════════════════════════
# FINANCE TOOLS
# ═════════════════════════════════════════════════════════════════════════════

def add_expense(input_text: str, **kwargs) -> str:
    """
    Add an expense to the tracker.
    FIX: reads amount, merchant, category from context["params"] when available.
    """
    context  = kwargs.get("context", {})
    amount   = float(_p(context, "amount", "0") or "0")
    merchant = _p(context, "merchant", "")
    category = _p(context, "category", "")

    # If params weren't extracted, use LLM
    if amount <= 0:
        import re
        parse_prompt = (
            f"Extract expense details from this text as JSON. "
            f"Fields: amount (number), merchant (string), "
            f"category (Food/Transport/Shopping/Entertainment/Health/Education/Bills/Other). "
            f"Return only JSON. Text: {input_text}"
        )
        raw = _call_ollama(parse_prompt)
        try:
            m    = re.search(r"\{.*\}", raw, re.DOTALL)
            data = json.loads(m.group()) if m else {}
            amount   = float(data.get("amount", 0) or 0)
            merchant = merchant or str(data.get("merchant", "Unknown"))
            category = category or str(data.get("category", "Other"))
        except Exception:
            pass

    if amount <= 0:
        return f"Could not parse expense amount from: {input_text}"

    merchant = merchant or "Unknown"
    category = category or "Other"

    db_path = Path.home() / "aria-agents" / "memory" / "short_term.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    if guard.file_write(str(db_path), f"expense {amount}", "add_expense"):
        return f"[DRY RUN] Would add expense: ₹{amount:.0f} at {merchant} ({category})"

    try:
        conn = sqlite3.connect(db_path)
        conn.execute("""CREATE TABLE IF NOT EXISTS expenses
            (id INTEGER PRIMARY KEY AUTOINCREMENT,
             date TEXT, amount REAL, merchant TEXT, category TEXT, notes TEXT)""")
        conn.execute(
            "INSERT INTO expenses (date, amount, merchant, category, notes) VALUES (?,?,?,?,?)",
            (datetime.date.today().isoformat(), amount, merchant, category, input_text),
        )
        conn.commit()
        conn.close()
        return f"Expense added: ₹{amount:.0f} at {merchant} ({category})"
    except Exception as exc:
        return f"Could not save expense: {exc}"


def expense_summary(input_text: str = "", **kwargs) -> str:
    """Show monthly expense summary by category."""
    db_path = Path.home() / "aria-agents" / "memory" / "short_term.db"
    if not db_path.exists():
        return "No expense data yet. Add expenses with: 'I spent 450 on Zomato'"
    try:
        conn  = sqlite3.connect(db_path)
        month = datetime.date.today().strftime("%Y-%m")
        rows  = conn.execute(
            "SELECT category, SUM(amount), COUNT(*) FROM expenses "
            "WHERE date LIKE ? GROUP BY category ORDER BY SUM(amount) DESC",
            (f"{month}%",),
        ).fetchall()
        conn.close()
        if not rows:
            return f"No expenses recorded for {month}"
        total = sum(r[1] for r in rows)
        lines = [f"Expenses for {month}:  Total ₹{total:.0f}\n"]
        for cat, amt, count in rows:
            pct = (amt / total * 100) if total else 0
            lines.append(f"  {cat:<15} ₹{amt:>7.0f}  ({pct:.0f}%)  {count} transactions")
        return "\n".join(lines)
    except Exception as exc:
        return f"Could not read expenses: {exc}"


def stock_price(input_text: str, **kwargs) -> str:
    """Get current stock price."""
    context = kwargs.get("context", {})
    symbol  = (_p(context, "symbol", input_text) or input_text).strip().upper()
    if not symbol.endswith((".NS", ".BO")):
        symbol = symbol + ".NS"
    try:
        import yfinance as yf
        ticker = yf.Ticker(symbol)
        info   = ticker.fast_info
        price  = info.last_price
        prev   = info.previous_close
        change = ((price - prev) / prev * 100) if prev else 0
        arrow  = "▲" if change >= 0 else "▼"
        return (
            f"{symbol}\n"
            f"  Current price : ₹{price:,.2f}\n"
            f"  Change today  : {arrow} {abs(change):.2f}%\n"
            f"  52-week high  : ₹{info.year_high:,.2f}\n"
            f"  52-week low   : ₹{info.year_low:,.2f}"
        )
    except ImportError:
        return "yfinance not installed. Run: pip install yfinance"
    except Exception as exc:
        return f"Could not fetch {symbol}: {exc}"


# ═════════════════════════════════════════════════════════════════════════════
# WEATHER
# ═════════════════════════════════════════════════════════════════════════════

def weather_fetch(input_text: str = "Bhimavaram", **kwargs) -> str:
    """Fetch weather for a city."""
    context = kwargs.get("context", {})
    city    = _p(context, "city", input_text) or input_text.strip() or "Bhimavaram"
    api_key = os.environ.get("OPENWEATHER_API_KEY", "")
    if not api_key or api_key == "your-key-here":
        return f"Weather for {city}: Set OPENWEATHER_API_KEY in .env (free at openweathermap.org)"
    if guard.api_call(f"weather {city}", "weather_fetch"):
        return f"[DRY RUN] Would fetch weather for {city}"
    try:
        import requests
        url  = f"https://api.openweathermap.org/data/2.5/weather?q={city}&appid={api_key}&units=metric"
        data = requests.get(url, timeout=10).json()
        if data.get("cod") != 200:
            return f"Weather error: {data.get('message', 'unknown error')}"
        w   = data["weather"][0]["description"].capitalize()
        t   = data["main"]["temp"]
        fl  = data["main"]["feels_like"]
        hum = data["main"]["humidity"]
        return (
            f"Weather in {city}:\n"
            f"  {w}\n"
            f"  Temperature : {t:.1f}°C  (feels like {fl:.1f}°C)\n"
            f"  Humidity    : {hum}%"
        )
    except Exception as exc:
        return f"Weather fetch failed: {exc}"


# ═════════════════════════════════════════════════════════════════════════════
# COMMUNICATION TOOLS (stubs — implement in later phases)
# ═════════════════════════════════════════════════════════════════════════════

def send_email(input_text: str, **kwargs) -> str:
    """Send an email via Gmail API."""
    if guard.api_call(f"Gmail send: {input_text[:60]}", "send_email"):
        return f"[DRY RUN] Would send email: {input_text[:80]}"
    return "(Gmail integration: add in Phase 4 — run: python3 tools/email_tools.py)"


def read_email(input_text: str = "", **kwargs) -> str:
    """Read recent emails from Gmail."""
    if guard.api_call("Gmail read inbox", "read_email"):
        return "[DRY RUN] Would fetch Gmail inbox"
    return "(Gmail integration: add in Phase 4 — run: python3 tools/email_tools.py)"


def whatsapp_send(input_text: str, **kwargs) -> str:
    """Send a WhatsApp message via WhatsApp Web."""
    if guard.browser(f"WhatsApp send: {input_text[:60]}", "whatsapp_send"):
        return f"[DRY RUN] Would send WhatsApp: {input_text[:80]}"
    return "(WhatsApp integration: add in Phase 4)"


def telegram_send(input_text: str, **kwargs) -> str:
    """Send a message via Telegram bot."""
    if guard.api_call(f"Telegram send: {input_text[:60]}", "telegram_send"):
        return f"[DRY RUN] Would send Telegram message: {input_text[:80]}"
    return "(Telegram integration: add in Phase 4)"


# ═════════════════════════════════════════════════════════════════════════════
# BROWSER TOOLS (stubs)
# ═════════════════════════════════════════════════════════════════════════════

def browser_open(input_text: str, **kwargs) -> str:
    context = kwargs.get("context", {})
    url     = _p(context, "url", input_text) or input_text
    if guard.browser(f"open {url[:60]}", "browser_open"):
        return f"[DRY RUN] Would open browser: {url}"
    return "(Browser tools: add in Phase 3)"

def browser_click(input_text: str, **kwargs) -> str:
    if guard.browser(f"click {input_text[:60]}", "browser_click"):
        return f"[DRY RUN] Would click: {input_text}"
    return "(Browser tools: add in Phase 3)"

def browser_fill_form(input_text: str, **kwargs) -> str:
    if guard.browser(f"fill form: {input_text[:60]}", "browser_fill_form"):
        return f"[DRY RUN] Would fill form: {input_text}"
    return "(Browser tools: add in Phase 3)"

def browser_scrape(input_text: str, **kwargs) -> str:
    return scrape_page(input_text, **kwargs)

def browser_screenshot(input_text: str = "", **kwargs) -> str:
    if guard.shell("scrot /tmp/aria_screen.png", "browser_screenshot"):
        return "[DRY RUN] Would take screenshot to /tmp/aria_screen.png"
    try:
        subprocess.run(["scrot", "/tmp/aria_screen.png"], timeout=5, check=False)
        return "Screenshot saved to /tmp/aria_screen.png"
    except Exception as exc:
        return f"Screenshot failed: {exc}"


# ═════════════════════════════════════════════════════════════════════════════
# KNOWLEDGE TOOLS
# ═════════════════════════════════════════════════════════════════════════════

def note_search(input_text: str, **kwargs) -> str:
    """Search local notes for a query."""
    context = kwargs.get("context", {})
    query   = _p(context, "query", input_text) or input_text
    vault   = Path.home() / "vault"
    if not vault.exists():
        vault = Path.home() / "Documents" / "notes"
    if not vault.exists():
        return "Notes folder not found. Create it at ~/vault/ or ~/Documents/notes/"
    results = []
    for md_file in vault.rglob("*.md"):
        try:
            content = md_file.read_text(encoding="utf-8", errors="replace")
            if query.lower() in content.lower():
                results.append(str(md_file.name))
        except Exception:
            pass
    if not results:
        return f"No notes found containing: {query}"
    return "Notes matching '{}':\n".format(query) + "\n".join(f"  • {r}" for r in results[:10])


def note_create(input_text: str, **kwargs) -> str:
    """Create a new markdown note."""
    context = kwargs.get("context", {})
    title   = _p(context, "title", "") or input_text[:50]
    content = _p(context, "content", "") or input_text
    vault   = Path.home() / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    fname = title.replace(" ", "_").replace("/", "-")[:40] + ".md"
    fpath = vault / fname
    if guard.file_write(str(fpath), content[:60], "note_create"):
        return f"[DRY RUN] Would create note: {fpath}"
    fpath.write_text(f"# {title}\n\n{content}", encoding="utf-8")
    return f"Note created: {fpath}"


# ═════════════════════════════════════════════════════════════════════════════
# PRODUCTIVITY TOOLS  (NEW — were in catalogue but missing from registry)
# ═════════════════════════════════════════════════════════════════════════════

def _tasks_db() -> Path:
    p = Path.home() / "aria-agents" / "memory" / "short_term.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p

def _ensure_tasks_table(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS tasks (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        title       TEXT NOT NULL,
        priority    INTEGER DEFAULT 3,
        due_date    TEXT DEFAULT '',
        project     TEXT DEFAULT '',
        status      TEXT DEFAULT 'pending',
        created_at  TEXT
    )""")
    conn.commit()

def task_add(input_text: str, **kwargs) -> str:
    """Add a task. params: title, priority (1-5), due_date (YYYY-MM-DD)."""
    context  = kwargs.get("context", {})
    title    = _p(context, "title", "") or input_text.strip()
    priority = int(_p(context, "priority", "3") or "3")
    due_date = _p(context, "due_date", "")

    if not title:
        return "Please provide a task title."

    db_path = _tasks_db()
    if guard.file_write(str(db_path), f"task: {title[:40]}", "task_add"):
        return f"[DRY RUN] Would add task: '{title}' (priority {priority})"

    try:
        conn = sqlite3.connect(db_path)
        _ensure_tasks_table(conn)
        conn.execute(
            "INSERT INTO tasks (title, priority, due_date, created_at) VALUES (?,?,?,?)",
            (title, priority, due_date, datetime.date.today().isoformat()),
        )
        conn.commit()
        conn.close()
        due = f"  due {due_date}" if due_date else ""
        return f"Task added: '{title}' (priority {priority}{due})"
    except Exception as exc:
        return f"Could not add task: {exc}"


def task_list(input_text: str = "", **kwargs) -> str:
    """Show pending tasks. params: project (filter)."""
    context = kwargs.get("context", {})
    project = _p(context, "project", "") or ""
    db_path = _tasks_db()
    if not db_path.exists():
        return "No tasks yet. Add one with: 'add task: finish assignment, high priority'"
    try:
        conn = sqlite3.connect(db_path)
        _ensure_tasks_table(conn)
        if project:
            rows = conn.execute(
                "SELECT id, title, priority, due_date FROM tasks WHERE status='pending' AND project=? ORDER BY priority DESC, id",
                (project,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title, priority, due_date FROM tasks WHERE status='pending' ORDER BY priority DESC, id",
            ).fetchall()
        conn.close()
        if not rows:
            return "No pending tasks."
        lines = ["Pending tasks:"]
        for row in rows:
            due  = f"  (due {row[3]})" if row[3] else ""
            pri  = "★" * row[2]
            lines.append(f"  [{row[0]}] {row[1]}  {pri}{due}")
        return "\n".join(lines)
    except Exception as exc:
        return f"Could not list tasks: {exc}"


def task_complete(input_text: str, **kwargs) -> str:
    """Mark a task done. params: task_id (number)."""
    context = kwargs.get("context", {})
    task_id = _p(context, "task_id", input_text).strip()
    import re
    num_m   = re.search(r"\d+", task_id)
    if not num_m:
        return "Please provide a task ID number. Use 'show my tasks' to see IDs."
    tid     = int(num_m.group())
    db_path = _tasks_db()
    try:
        conn = sqlite3.connect(db_path)
        _ensure_tasks_table(conn)
        row = conn.execute("SELECT title FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row:
            conn.close()
            return f"Task {tid} not found."
        conn.execute("UPDATE tasks SET status='done' WHERE id=?", (tid,))
        conn.commit()
        conn.close()
        return f"Done: [{tid}] {row[0]}"
    except Exception as exc:
        return f"Could not complete task: {exc}"


def _habits_db() -> Path:
    return _tasks_db()  # same DB, different table

def _ensure_habits_table(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS habits (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        habit_name   TEXT NOT NULL,
        logged_at    TEXT,
        notes        TEXT DEFAULT ''
    )""")
    conn.commit()

def habit_log(input_text: str, **kwargs) -> str:
    """Log a completed habit. params: habit_name."""
    context    = kwargs.get("context", {})
    habit_name = _p(context, "habit_name", "") or input_text.strip()
    if not habit_name:
        return "Please name the habit you completed."

    db_path = _habits_db()
    if guard.file_write(str(db_path), f"habit: {habit_name}", "habit_log"):
        return f"[DRY RUN] Would log habit: '{habit_name}'"

    try:
        conn = sqlite3.connect(db_path)
        _ensure_habits_table(conn)
        conn.execute(
            "INSERT INTO habits (habit_name, logged_at) VALUES (?,?)",
            (habit_name, datetime.datetime.now().isoformat()),
        )
        conn.commit()
        # Calculate streak
        rows = conn.execute(
            "SELECT DATE(logged_at) FROM habits WHERE habit_name=? ORDER BY logged_at DESC LIMIT 30",
            (habit_name,),
        ).fetchall()
        conn.close()
        dates = sorted({r[0] for r in rows}, reverse=True)
        streak = 1
        for i in range(1, len(dates)):
            d0 = datetime.date.fromisoformat(dates[i-1])
            d1 = datetime.date.fromisoformat(dates[i])
            if (d0 - d1).days == 1:
                streak += 1
            else:
                break
        return f"Habit logged: '{habit_name}'  Current streak: {streak} day{'s' if streak > 1 else ''}"
    except Exception as exc:
        return f"Could not log habit: {exc}"


def habit_status(input_text: str = "", **kwargs) -> str:
    """Show today's habit completions."""
    db_path = _habits_db()
    if not db_path.exists():
        return "No habits logged yet. Try: 'I did 30 pushups'"
    try:
        conn  = sqlite3.connect(db_path)
        _ensure_habits_table(conn)
        today = datetime.date.today().isoformat()
        rows  = conn.execute(
            "SELECT habit_name, logged_at FROM habits WHERE DATE(logged_at)=? ORDER BY logged_at",
            (today,),
        ).fetchall()
        conn.close()
        if not rows:
            return "No habits logged today yet."
        lines = [f"Habits logged today ({today}):"]
        for name, ts in rows:
            t = datetime.datetime.fromisoformat(ts).strftime("%H:%M")
            lines.append(f"  {t}  {name}")
        return "\n".join(lines)
    except Exception as exc:
        return f"Could not get habit status: {exc}"


# ─── Focus timer (Pomodoro) ───────────────────────────────────────────────────
_focus_timer_thread: threading.Thread | None = None
_focus_stop_event   = threading.Event()

def focus_start(input_text: str = "", **kwargs) -> str:
    """Start a Pomodoro focus timer. params: work_minutes (default 25)."""
    global _focus_timer_thread, _focus_stop_event
    context  = kwargs.get("context", {})
    mins_str = _p(context, "work_minutes", input_text) or "25"
    import re
    num_m = re.search(r"\d+", mins_str)
    mins  = int(num_m.group()) if num_m else 25

    if _focus_timer_thread and _focus_timer_thread.is_alive():
        return "Focus timer is already running. Type 'stop focus timer' to end it."

    _focus_stop_event.clear()

    def _timer():
        deadline = time.time() + mins * 60
        try:
            subprocess.run(["notify-send", "ARIA Focus", f"Focus session started: {mins} minutes"], check=False, timeout=3)
        except Exception:
            pass
        while time.time() < deadline:
            if _focus_stop_event.is_set():
                return
            time.sleep(5)
        try:
            subprocess.run(["notify-send", "-u", "critical", "ARIA Focus", "Time's up! Take a 5-minute break."], check=False, timeout=3)
        except Exception:
            pass

    _focus_timer_thread = threading.Thread(target=_timer, daemon=True, name="aria-focus")
    _focus_timer_thread.start()
    return f"Focus timer started: {mins} minutes. Notifications will alert you when done."


def focus_stop(input_text: str = "", **kwargs) -> str:
    """Stop the focus timer."""
    _focus_stop_event.set()
    return "Focus timer stopped."


# ─── Daily journal ────────────────────────────────────────────────────────────

def daily_journal(input_text: str = "", **kwargs) -> str:
    """Write or view today's journal entry. params: note (text to add)."""
    context    = kwargs.get("context", {})
    note       = _p(context, "note", "") or input_text.strip()
    journal_dir = Path.home() / "aria-agents" / "journal"
    journal_dir.mkdir(parents=True, exist_ok=True)

    today_file = journal_dir / f"{datetime.date.today().isoformat()}.md"

    if not note:
        # View today's entry
        if today_file.exists():
            return today_file.read_text(encoding="utf-8")
        return f"No journal entry for today yet. Say 'add journal: your thoughts' to write one."

    # Append to today's file
    if guard.file_write(str(today_file), note[:60], "daily_journal"):
        return f"[DRY RUN] Would add journal entry: {note[:60]}"

    header = f"# Journal — {datetime.date.today().strftime('%A, %d %B %Y')}\n\n"
    ts     = datetime.datetime.now().strftime("%H:%M")

    if today_file.exists():
        existing = today_file.read_text(encoding="utf-8")
        content  = existing + f"\n---\n**{ts}**\n{note}\n"
    else:
        content = header + f"**{ts}**\n{note}\n"

    today_file.write_text(content, encoding="utf-8")
    return f"Journal entry added ({ts}): {note[:80]}"


# ═════════════════════════════════════════════════════════════════════════════
# TOOL REGISTRY — central lookup dict
# ═════════════════════════════════════════════════════════════════════════════
TOOL_REGISTRY: dict[str, Any] = {
    # Utilities
    "get_time":           get_time,
    "notify_desktop":     notify_desktop,
    "lock_screen":        lock_screen,
    "system_stats":       system_stats,
    "launch_app":         launch_app,
    "set_volume":         set_volume,
    "run_shell":          run_shell,
    # File
    "read_file":          read_file,
    "write_file":         write_file,
    "search_files":       search_files,
    "list_directory":     list_directory,
    "ocr_image":          ocr_image,
    "pdf_extract":        pdf_extract,
    "find_duplicates":    find_duplicates,
    "organise_folder":    organise_folder,
    # Web
    "search_web":         search_web,
    "scrape_page":        scrape_page,
    "research_pipeline":  research_pipeline,
    "youtube_transcript": youtube_transcript,
    "fetch_rss_news":     fetch_rss_news,
    "google_trends":      google_trends,
    # Content
    "draft_text":         draft_text,
    "summarise":          summarise,
    "translate":          translate,
    "fix_grammar":        fix_grammar,
    "extract_key_points": extract_key_points,
    "debug_code":         debug_code,
    "explain_code":       explain_code,
    "write_function":     write_function,
    # Calendar
    "calendar_add":       calendar_add,
    "calendar_list":      calendar_list,
    "extract_deadline":   extract_deadline,
    # Finance
    "add_expense":        add_expense,
    "expense_summary":    expense_summary,
    "stock_price":        stock_price,
    # Communication
    "send_email":         send_email,
    "read_email":         read_email,
    "whatsapp_send":      whatsapp_send,
    "telegram_send":      telegram_send,
    # Browser
    "browser_open":       browser_open,
    "browser_click":      browser_click,
    "browser_fill_form":  browser_fill_form,
    "browser_scrape":     browser_scrape,
    "browser_screenshot": browser_screenshot,
    # Knowledge
    "note_search":        note_search,
    "note_create":        note_create,
    # Productivity  (were MISSING — now added)
    "task_add":           task_add,
    "task_list":          task_list,
    "task_complete":      task_complete,
    "habit_log":          habit_log,
    "habit_status":       habit_status,
    "focus_start":        focus_start,
    "focus_stop":         focus_stop,
    "daily_journal":      daily_journal,
    # Weather
    "weather_fetch":      weather_fetch,
}


def get_tool_schemas() -> list[dict]:
    """Return tool schemas in Claude API tool_use format."""
    schemas = []
    for name, fn in TOOL_REGISTRY.items():
        doc = (fn.__doc__ or "").strip().split("\n")[0]
        schemas.append({
            "name": name,
            "description": doc,
            "input_schema": {
                "type": "object",
                "properties": {
                    "input_text": {
                        "type": "string",
                        "description": "The input text or parameter for this tool",
                    }
                },
                "required": ["input_text"],
            },
        })
    return schemas


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print(f"Tool registry loaded: {len(TOOL_REGISTRY)} tools\n")
    for name in sorted(TOOL_REGISTRY.keys()):
        fn  = TOOL_REGISTRY[name]
        doc = (fn.__doc__ or "").strip().split("\n")[0][:60]
        print(f"  {name:<25} {doc}")
    print()
    print("Quick tests:")
    print("  get_time()    →", get_time())
    print("  system_stats()→", system_stats()[:80])
    print()
    print("write_file with params context:")
    result = write_file("ignored raw input", context={
        "params": {"path": "/tmp/aria_test_imptext.txt", "content": ""}
    })
    print("  →", result)
