"""
ARIA Intent Parser  (v3 — Claude-first, fully dynamic)
=======================================================

WHY THE OLD VERSION WAS WRONG
------------------------------
The old parser had a static TOOL_CATALOGUE with specific keywords like:
  "Create or write a file.  params: path ..."
  "List files inside a folder.  params: path ..."

This forced users to phrase requests in ways the catalogue recognised.
"hiii" → fell through to draft_text (wrong — should just greet back)
"create a file named B7rocks" → matched write_file (fragile keyword match)

THE NEW APPROACH
----------------
No static keyword list. Claude reads the TOOL LIST (just names + brief
one-liner descriptions) and uses its full language understanding to:
  1. Figure out what the user ACTUALLY wants — any phrasing works
  2. Extract the exact parameters needed
  3. Decide if this needs multiple tools chained

Since you now have a Claude API key, Claude Haiku is the primary brain.
Ollama is the fallback. Regex is only used if both APIs are unreachable.

RESULT
------
User: "hiii"              → draft_text  (greet back naturally)
User: "create imptext"    → write_file  path=~/imptext.txt
User: "what's in my dl"   → list_directory path=~/Downloads
User: "remind me exam fri" → calendar_add title=exam datetime=friday
User: "i did yoga"        → habit_log   habit_name=yoga
User: "what tf is this code doing" → explain_code  (casual phrasing works)
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("aria.intent_parser")
_PROJECT = Path(__file__).parent.parent


# ─── Tool list — minimal descriptions for Claude to reason about ─────────────
# No keywords. No prescriptive phrasing. Just: name + what it does.
# Claude already knows what "write_file" means. We just need to list the tools.
_TOOL_LIST = """
write_file        — create or write a file on disk
read_file         — read contents of a file
list_directory    — list files inside a folder/directory
search_files      — find files by name or type across home directory
find_duplicates   — find duplicate files in a folder
organise_folder   — auto-sort a folder by file type
ocr_image         — extract text from an image using OCR
pdf_extract       — extract text from a PDF file
search_web        — search the internet for information
scrape_page       — fetch and read content from a URL
research_pipeline — deep research: search + scrape + summarise
youtube_transcript— get transcript/subtitles from a YouTube video
fetch_rss_news    — get latest news headlines
google_trends     — get Google Trends data for a keyword
draft_text        — write, compose, or answer anything in text
summarise         — summarise a piece of text
translate         — translate text between languages
fix_grammar       — fix grammar and spelling in text
extract_key_points— pull out key points from text
run_shell         — execute a whitelisted shell command
system_stats      — show CPU, RAM, disk, battery usage
launch_app        — open an application by name
set_volume        — set or mute system audio volume
lock_screen       — lock the computer screen
calendar_add      — add a reminder, event, or alarm
calendar_list     — show upcoming calendar events
extract_deadline  — find dates/deadlines mentioned in text
add_expense       — log a money expense
expense_summary   — show monthly spending summary
stock_price       — get current stock/share price
browser_open      — open a URL in the web browser
browser_scrape    — extract data from a webpage
browser_screenshot— take a screenshot of the screen
send_email        — compose and send an email
read_email        — read recent inbox emails
whatsapp_send     — send a WhatsApp message
telegram_send     — send a Telegram message
debug_code        — find and fix a code error
explain_code      — explain what code does
write_function    — write a Python function
note_search       — search Obsidian/local notes
note_create       — create a new note
task_add          — add a to-do task
task_list         — show pending tasks
task_complete     — mark a task as done
habit_log         — log that a habit was completed today
habit_status      — show today's habit completions
focus_start       — start a Pomodoro focus timer
focus_stop        — stop the focus timer
daily_journal     — write or read today's journal entry
weather_fetch     — get weather for a city
get_time          — get current date and time
notify_desktop    — show a desktop notification
"""

# ─── The master prompt Claude receives ───────────────────────────────────────
_SYSTEM_PROMPT = """\
You are the intent parser for ARIA, a personal AI assistant on Ubuntu Linux.
The user is {user_name} located in India.
Today is {today}.
Home directory: {home}

AVAILABLE TOOLS:
{tool_list}

Your job: understand what the user wants from their message (any language, \
any phrasing, slang, casual, formal — all work) and output a JSON plan.

OUTPUT FORMAT — return ONLY a JSON object, nothing else:
{{
  "tool": "<primary tool name from the list>",
  "params": {{
    "<param_name>": "<value extracted from user message>"
  }},
  "multi_step": ["<tool1>", "<tool2>"],
  "complexity": <1-5>,
  "reasoning": "<one sentence>"
}}

PARAM EXTRACTION RULES:
- Extract EXACT values from the user's words
- File paths: always build a full path e.g. ~/Documents/notes.txt
- Folder names: expand to full paths (downloads→~/Downloads, documents→~/Documents, desktop→~/Desktop, home→~)
- If a filename has no extension, add .txt
- If content not specified, use ""
- Dates: keep natural language as-is (e.g. "friday 10am", "tomorrow", "march 25")
- multi_step: list ALL tools needed in order if this needs >1 step, else []
- complexity: 1=trivial (file ops, time, weather), 3=medium (research, email draft), 5=complex (multi-step reasoning)

EXAMPLES:
user: "create a txt file in documents named imptext"
→ {{"tool":"write_file","params":{{"path":"~/Documents/imptext.txt","content":""}},"multi_step":[],"complexity":1,"reasoning":"create empty text file"}}

user: "what files are in my downloads"
→ {{"tool":"list_directory","params":{{"path":"~/Downloads"}},"multi_step":[],"complexity":1,"reasoning":"list downloads folder"}}

user: "hiii"
→ {{"tool":"draft_text","params":{{"prompt":"The user said hi. Greet them warmly and ask how you can help.","quality":"fast"}},"multi_step":[],"complexity":1,"reasoning":"casual greeting"}}

user: "what tf is this error AttributeError line 42"
→ {{"tool":"debug_code","params":{{"error":"AttributeError line 42","code":""}},"multi_step":[],"complexity":3,"reasoning":"debug code error"}}

user: "i spent 350 on zomato"
→ {{"tool":"add_expense","params":{{"amount":"350","merchant":"Zomato","category":"Food"}},"multi_step":[],"complexity":1,"reasoning":"log food expense"}}

user: "research async python and write me a linkedin post about it"
→ {{"tool":"research_pipeline","params":{{"query":"async python"}},"multi_step":["research_pipeline","draft_text"],"complexity":3,"reasoning":"research then write post"}}

user: "i did 30 pushups"
→ {{"tool":"habit_log","params":{{"habit_name":"pushups"}},"multi_step":[],"complexity":1,"reasoning":"log exercise habit"}}

user: "remind me about my ML exam this friday at 9am"
→ {{"tool":"calendar_add","params":{{"title":"ML exam","datetime":"this friday 9am"}},"multi_step":[],"complexity":1,"reasoning":"add calendar reminder"}}
"""


@dataclass
class IntentResult:
    tool:       str
    params:     dict[str, Any] = field(default_factory=dict)
    complexity: int            = 2
    reasoning:  str            = ""
    multi_step: list[str]      = field(default_factory=list)
    model_used: str            = ""
    raw_input:  str            = ""

    @property
    def tools(self) -> list[str]:
        """Return the full tool chain (multi_step if set, else single tool)."""
        if self.multi_step and len(self.multi_step) > 1:
            return self.multi_step
        return [self.tool]

    def __str__(self) -> str:
        return (
            f"IntentResult:\n"
            f"  tool      : {self.tool}\n"
            f"  params    : {self.params}\n"
            f"  tools     : {self.tools}\n"
            f"  complexity: {self.complexity}\n"
            f"  reasoning : {self.reasoning}\n"
            f"  model     : {self.model_used}"
        )


# ─── Valid tool names (extracted from _TOOL_LIST) ────────────────────────────
def _extract_valid_tools() -> set[str]:
    names = set()
    for line in _TOOL_LIST.splitlines():
        line = line.strip()
        if line and "—" in line:
            name = line.split("—")[0].strip()
            if name and re.match(r"^[a-z][a-z_]+$", name):
                names.add(name)
    return names

_VALID_TOOLS = _extract_valid_tools()


class IntentParser:
    """
    Converts ANY user message into a structured tool call with parameters.

    Priority chain:
      1. Claude Haiku  (primary — fast, cheap, great at understanding intent)
      2. Ollama        (local fallback — any available model)
      3. Regex         (last resort — only param extraction, no LLM routing)
    """

    def __init__(self) -> None:
        self._home = str(Path.home())

    # ── Public API ─────────────────────────────────────────────────────────────
    def parse(self, user_input: str) -> IntentResult:
        """Parse any user message. Never raises — always returns something usable."""
        if not user_input or not user_input.strip():
            return IntentResult(
                tool="draft_text",
                params={"prompt": "The user sent an empty message. Ask what they need.", "quality": "fast"},
                reasoning="empty input", model_used="none",
            )

        user_input = user_input.strip()

        # 1. Try Claude Haiku (primary — they have the key)
        result = self._parse_with_claude(user_input)
        if result:
            return result

        # 2. Try Ollama (local fallback)
        result = self._parse_with_ollama(user_input)
        if result:
            return result

        # 3. Regex param extraction (absolute last resort)
        logger.warning("IntentParser: both LLMs unavailable — using regex fallback")
        return self._regex_fallback(user_input)

    # ── Claude Haiku (primary) ─────────────────────────────────────────────────
    def _parse_with_claude(self, user_input: str) -> Optional[IntentResult]:
        api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if not api_key or api_key in ("your-key-here", ""):
            return None

        try:
            import anthropic
            client = anthropic.Anthropic(api_key=api_key)

            system = _SYSTEM_PROMPT.format(
                user_name = Path.home().name,
                today     = date.today().strftime("%A, %d %B %Y"),
                home      = self._home,
                tool_list = _TOOL_LIST,
            )

            msg = client.messages.create(
                model      = "claude-haiku-4-5",
                max_tokens = 512,
                system     = system,
                messages   = [{"role": "user", "content": user_input}],
            )
            raw = msg.content[0].text.strip()
            logger.debug("Claude raw: %s", raw[:200])
            result = self._parse_json(raw, user_input)
            if result:
                result.model_used = "claude-haiku-4-5"
            return result

        except ImportError:
            logger.warning("anthropic library not installed")
        except Exception as exc:
            logger.warning("Claude parse error: %s", exc)
        return None

    # ── Ollama fallback ────────────────────────────────────────────────────────
    def _parse_with_ollama(self, user_input: str) -> Optional[IntentResult]:
        try:
            import ollama as _o
        except ImportError:
            logger.warning("ollama library not installed")
            return None

        model = self._detect_ollama_model()
        if not model:
            return None

        system = _SYSTEM_PROMPT.format(
            user_name = Path.home().name,
            today     = date.today().strftime("%A, %d %B %Y"),
            home      = self._home,
            tool_list = _TOOL_LIST,
        )
        # For Ollama, embed system in the user message since not all models support system role well
        prompt = f"{system}\n\nUSER MESSAGE: {user_input}\n\nJSON:"

        try:
            response = _o.chat(
                model   = model,
                messages= [{"role": "user", "content": prompt}],
                options = {"temperature": 0.05, "num_predict": 400},
            )
            raw = response["message"]["content"].strip()
            logger.debug("Ollama raw: %s", raw[:200])
            result = self._parse_json(raw, user_input)
            if result:
                result.model_used = f"ollama:{model}"
            return result
        except Exception as exc:
            logger.warning("Ollama parse error: %s", exc)
        return None

    def _detect_ollama_model(self) -> Optional[str]:
        """Find the best available Ollama model — works with any installed model."""
        try:
            import ollama as _o
            available   = _o.list()
            model_names = [m["name"] for m in available.get("models", [])]
            if not model_names:
                return None
            # Prefer instruction-tuned models
            preferred_patterns = ["qwen2.5", "qwen2", "mistral", "llama3", "gemma", "phi", "deepseek"]
            for pat in preferred_patterns:
                for name in model_names:
                    if pat in name.lower():
                        return name
            return model_names[0]  # use whatever is available
        except Exception as exc:
            logger.debug("Could not list Ollama models: %s", exc)
        return None

    # ── JSON parser ────────────────────────────────────────────────────────────
    def _parse_json(self, raw: str, user_input: str) -> Optional[IntentResult]:
        """Parse the LLM JSON response into an IntentResult."""
        # Strip markdown fences
        raw = re.sub(r"```(?:json)?\s*", "", raw)
        raw = re.sub(r"```\s*", "", raw).strip()

        start = raw.find("{")
        end   = raw.rfind("}")
        if start == -1 or end <= start:
            logger.warning("No JSON in response: %r", raw[:120])
            return None

        try:
            data = json.loads(raw[start : end + 1])
        except json.JSONDecodeError as exc:
            logger.warning("JSON decode error: %s | raw: %r", exc, raw[:120])
            return None

        tool       = str(data.get("tool", "")).strip()
        params     = data.get("params", {}) or {}
        complexity = max(1, min(5, int(data.get("complexity", 2) or 2)))
        reasoning  = str(data.get("reasoning", ""))
        multi_step = data.get("multi_step", []) or []

        # Validate / fix tool name
        if tool not in _VALID_TOOLS:
            tool = self._closest_tool(tool)

        if not isinstance(params, dict):
            params = {}
        # Stringify all param values
        params = {k: str(v) if v is not None else "" for k, v in params.items()}

        # Validate multi_step
        if isinstance(multi_step, list):
            multi_step = [t for t in multi_step if t in _VALID_TOOLS]
        else:
            multi_step = []

        return IntentResult(
            tool       = tool,
            params     = params,
            complexity = complexity,
            reasoning  = reasoning,
            multi_step = multi_step,
            raw_input  = user_input,
        )

    def _closest_tool(self, unknown: str) -> str:
        """Fuzzy match an unrecognised tool name to the closest valid one."""
        u = unknown.lower()
        # Direct substring match
        for valid in _VALID_TOOLS:
            if u in valid or valid in u:
                return valid
        # Common aliases
        aliases = {
            "create_file": "write_file", "make_file": "write_file",
            "new_file": "write_file",    "touch": "write_file",
            "list_files": "list_directory", "ls": "list_directory",
            "dir": "list_directory",     "find_file": "search_files",
            "open_app": "launch_app",    "remind": "calendar_add",
            "schedule": "calendar_add",  "set_reminder": "calendar_add",
            "show_tasks": "task_list",   "done": "task_complete",
            "log_habit": "habit_log",    "pomodoro": "focus_start",
        }
        if u in aliases:
            return aliases[u]
        logger.warning("Unknown tool %r — defaulting to draft_text", unknown)
        return "draft_text"

    # ── Regex last resort ──────────────────────────────────────────────────────
    def _regex_fallback(self, user_input: str) -> IntentResult:
        """
        Pure regex routing — only used when ALL LLMs are unreachable.
        Deliberately simple: match the most obvious patterns first.
        If unsure, always fall through to draft_text so ARIA still responds.
        """
        lower = user_input.lower()
        home  = str(Path.home())

        # FILE CREATION
        if re.search(r"\b(create|make|new|touch|write)\b.{0,40}\b(file|txt|document|note|py|md|html|json|yaml)\b", lower):
            path = self._rx_file_path(user_input)
            return IntentResult(tool="write_file", params={"path": path, "content": ""},
                                complexity=1, reasoning="create file", model_used="regex")

        # DIRECTORY LISTING
        if re.search(r"\b(list|show|what|ls|what.s in)\b.{0,30}\b(file|folder|download|document|desktop|picture|music|video)\b"
                     r"|files? in\b|contents? of\b", lower):
            folder = self._rx_folder(user_input)
            return IntentResult(tool="list_directory", params={"path": folder},
                                complexity=1, reasoning="list directory", model_used="regex")

        # FILE SEARCH
        if re.search(r"\b(find|locate|where is|search for)\b.{0,30}\b(my|the|file|resume|report|pdf|document)\b", lower):
            q = re.sub(r"\b(find|locate|where is|search for|my|the)\b", "", lower).strip()
            return IntentResult(tool="search_files", params={"query": q or user_input},
                                complexity=1, reasoning="search files", model_used="regex")

        # CALENDAR
        if re.search(r"\b(remind|reminder|schedule|event|alarm|meeting|exam|deadline)\b", lower):
            return IntentResult(tool="calendar_add",
                                params={"title": user_input[:60], "datetime": user_input},
                                complexity=2, reasoning="calendar event", model_used="regex")

        # EXPENSE
        if re.search(r"\b(spent|paid|expense|₹|rs\.?)\b", lower):
            amt_m = re.search(r"(\d+(?:\.\d+)?)", user_input)
            amt   = amt_m.group(1) if amt_m else "0"
            return IntentResult(tool="add_expense",
                                params={"amount": amt, "merchant": "Unknown", "category": "Other"},
                                complexity=1, reasoning="log expense", model_used="regex")

        # HABIT LOG
        if re.search(r"\b(i did|i completed|i finished|log habit|did my)\b", lower):
            habit = re.sub(r"\b(i did|i completed|i finished|log|habit|today|my)\b", "", lower).strip()
            return IntentResult(tool="habit_log", params={"habit_name": habit or user_input},
                                complexity=1, reasoning="log habit", model_used="regex")

        # SYSTEM
        if re.search(r"\b(cpu|ram|battery|disk|system stats|memory usage)\b", lower):
            return IntentResult(tool="system_stats", params={}, complexity=1,
                                reasoning="system stats", model_used="regex")

        if re.search(r"\b(lock screen|lock my screen)\b", lower):
            return IntentResult(tool="lock_screen", params={}, complexity=1,
                                reasoning="lock screen", model_used="regex")

        if re.search(r"\b(what time|current time|what date|what day)\b", lower):
            return IntentResult(tool="get_time", params={}, complexity=1,
                                reasoning="get time", model_used="regex")

        if re.search(r"\b(weather|forecast|rain)\b", lower):
            city_m = re.search(r"\b(?:in|at|for)\s+([A-Za-z][a-z ]{2,20})\b", user_input)
            city   = city_m.group(1).strip() if city_m else "Hyderabad"
            return IntentResult(tool="weather_fetch", params={"city": city},
                                complexity=1, reasoning="weather", model_used="regex")

        if re.search(r"\b(stock|share price|nse|nifty)\b", lower):
            sym_m = re.search(r"\b([A-Z]{2,10})\b", user_input)
            sym   = (sym_m.group(1) + ".NS") if sym_m else "NIFTY.NS"
            return IntentResult(tool="stock_price", params={"symbol": sym},
                                complexity=1, reasoning="stock price", model_used="regex")

        if re.search(r"\b(research|search online|google|look up)\b", lower):
            q = re.sub(r"\b(research|search for|google|look up|tell me about)\b", "", user_input, flags=re.I).strip()
            return IntentResult(tool="research_pipeline", params={"query": q or user_input},
                                complexity=3, reasoning="web research", model_used="regex")

        # DEFAULT — ARIA responds in text to anything not matched
        return IntentResult(
            tool      = "draft_text",
            params    = {"prompt": user_input, "quality": "fast"},
            complexity = 2,
            reasoning  = "general response",
            model_used = "regex",
        )

    # ── Regex helpers ──────────────────────────────────────────────────────────
    def _rx_file_path(self, text: str) -> str:
        FOLDERS = {
            "documents": "~/Documents", "document": "~/Documents",
            "downloads": "~/Downloads", "download": "~/Downloads",
            "desktop":   "~/Desktop",   "pictures": "~/Pictures",
            "music":     "~/Music",     "videos":   "~/Videos",
            "home":      "~",           "tmp":      "/tmp", "temp": "/tmp",
        }
        folder = "~"
        m = re.search(r"\b(?:in|on|inside|at)\s+(?:the\s+|my\s+)?(\w+)\s*(?:folder|directory)?\b", text, re.I)
        if m:
            folder = FOLDERS.get(m.group(1).lower(), f"~/{m.group(1).capitalize()}")

        # Extract filename
        name_m   = re.search(r'\b(?:named?|called?|with name|file named?)\s+["\']?([\w.\-]+)["\']?', text, re.I)
        quoted_m = re.search(r'["\']([\w][\w. \-]+)["\']', text)
        ext_m    = re.search(r'\b([\w\-]+\.(?:txt|py|md|html|json|yaml|csv|sh|js))\b', text, re.I)

        if name_m:
            filename = name_m.group(1)
        elif ext_m:
            filename = ext_m.group(1)
        elif quoted_m:
            filename = quoted_m.group(1).strip().replace(" ", "_")
        else:
            # Last meaningful word
            stop = {"file","text","folder","dir","the","a","an","in","on","my","create","make",
                    "new","write","save","with","name","called","named","please","can","you","me"}
            for w in reversed(text.split()):
                w2 = w.strip(".,!?")
                if len(w2) > 1 and w2.lower() not in stop and re.match(r"^\w[\w\-]*$", w2):
                    filename = w2
                    break
            else:
                filename = "untitled"

        if "." not in filename:
            lower = text.lower()
            if "python" in lower or ".py" in lower:     filename += ".py"
            elif "markdown" in lower or ".md" in lower: filename += ".md"
            elif "html" in lower:                        filename += ".html"
            elif "json" in lower:                        filename += ".json"
            elif "yaml" in lower:                        filename += ".yaml"
            elif "csv" in lower:                         filename += ".csv"
            else:                                        filename += ".txt"

        return f"{folder}/{filename}"

    def _rx_folder(self, text: str) -> str:
        FOLDERS = {
            "downloads": "~/Downloads", "download": "~/Downloads",
            "documents": "~/Documents", "document": "~/Documents",
            "desktop":   "~/Desktop",   "pictures": "~/Pictures",
            "photos":    "~/Pictures",  "music":    "~/Music",
            "videos":    "~/Videos",    "home":     "~",
            "tmp":       "/tmp",        "temp":     "/tmp",
        }
        lower = text.lower()
        for name, path in sorted(FOLDERS.items(), key=lambda x: -len(x[0])):
            if name in lower:
                return path
        m = re.search(r"(/[\w/~.]+|~/[\w/.]+)", text)
        return m.group(1) if m else "~/Downloads"

    def __repr__(self) -> str:
        return f"IntentParser(tools={len(_VALID_TOOLS)}, mode=claude-haiku-first)"


# ─── Module singleton ─────────────────────────────────────────────────────────
intent_parser = IntentParser()


# ─── CLI test ─────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(_PROJECT))
    p = IntentParser()
    print(repr(p))
    print(f"Valid tools: {len(_VALID_TOOLS)}\n")

    tests = [
        "hiii",
        'create a text file in documents named "imptext"',
        'create a file in my home folder with name "B7rocks"',
        "what files are in my downloads",
        "what tf is in my desktop folder",
        "find my resume",
        "remind me about exam this friday at 9am",
        "i spent 450 on zomato",
        "what time is it",
        "i did 30 pushups today",
        "cpu usage",
        "stock price of TCS",
        "translate hello to Telugu",
        "research python async programming and write a linkedin post",
        "fix grammar: their going to the market",
    ]

    print(f"{'Input':<55} {'Tool':<22} {'Params (truncated)'}")
    print("─" * 100)
    for inp in tests:
        result     = p.parse(inp)
        key_params = ", ".join(f"{k}={str(v)[:18]}" for k, v in result.params.items())[:45]
        model_s    = result.model_used.split(":")[-1][:10] if result.model_used else "?"
        print(f"{inp[:54]:<55} {result.tool:<22} {key_params}  [{model_s}]")
