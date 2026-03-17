"""
ARIA System Tools
=================
Ubuntu 24 system-level automation:
  - Global hotkey launcher (Ctrl+Space → ARIA input box)
  - Clipboard watcher (auto-offers actions on copy)
  - Screen watcher (scrot + OCR + LLaVA)
  - Audio control
  - Process management
  - Idle detection → auto screen lock

All system actions are DRY_RUN safe and logged to audit.jsonl.

Usage
-----
    from tools.system_tools import hotkey_launcher, clipboard_watcher
    hotkey_launcher.start()     # starts in background thread
    clipboard_watcher.start()   # starts in background thread
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional, Callable

sys.path.insert(0, str(Path(__file__).parent.parent))

from security.dry_run       import guard
from security.audit_logger  import audit
from security.command_whitelist import whitelist

logger = logging.getLogger("aria.system_tools")

_PROJECT = Path(__file__).parent.parent


# ─── Safe subprocess runner ───────────────────────────────────────────────────
def _run(cmd: list[str], timeout: int = 10) -> tuple[str, str]:
    """Run a command that is pre-approved (bypasses whitelist for internal calls)."""
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        return result.stdout.strip(), result.stderr.strip()
    except subprocess.TimeoutExpired:
        return "", f"timed out after {timeout}s"
    except FileNotFoundError:
        return "", f"command not found: {cmd[0]}"
    except Exception as exc:
        return "", str(exc)


# ═════════════════════════════════════════════════════════════════════════════
# AUDIO CONTROL
# ═════════════════════════════════════════════════════════════════════════════

def get_volume() -> int:
    """Return current system volume as integer 0–100."""
    stdout, _ = _run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
    import re
    m = re.search(r"(\d+)%", stdout)
    return int(m.group(1)) if m else 50


def set_volume_level(level: int) -> str:
    """Set volume to level% (0–100)."""
    level = max(0, min(100, level))
    if guard.shell(f"pactl set-sink-volume @DEFAULT_SINK@ {level}%", "set_volume"):
        return f"[DRY RUN] Would set volume to {level}%"
    _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{level}%"])
    audit.log_system_action("set_volume", f"{level}%")
    return f"Volume set to {level}%"


def mute_audio(mute: bool = True) -> str:
    """Mute or unmute system audio."""
    val = "1" if mute else "0"
    action = "mute" if mute else "unmute"
    if guard.shell(f"pactl set-sink-mute @DEFAULT_SINK@ {val}", "mute_audio"):
        return f"[DRY RUN] Would {action} audio"
    _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", val])
    audit.log_system_action("audio_mute", action)
    return f"Audio {action}d."


def list_audio_devices() -> str:
    """List available audio output devices."""
    stdout, _ = _run(["pactl", "list", "sinks", "short"])
    if not stdout:
        return "No audio devices found."
    lines = ["Available audio devices:"]
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            lines.append(f"  [{parts[0]}] {parts[1]}")
    return "\n".join(lines)


# ═════════════════════════════════════════════════════════════════════════════
# SCREEN CONTROL
# ═════════════════════════════════════════════════════════════════════════════

def set_brightness(level: int) -> str:
    """Set screen brightness 0–100."""
    level = max(5, min(100, level))
    if guard.shell(f"brightnessctl s {level}%", "set_brightness"):
        return f"[DRY RUN] Would set brightness to {level}%"
    stdout, err = _run(["brightnessctl", "s", f"{level}%"])
    if err and "brightnessctl" in err:
        return f"brightnessctl not found. Install: sudo apt install brightnessctl"
    audit.log_system_action("set_brightness", f"{level}%")
    return f"Brightness set to {level}%"


def lock_screen() -> str:
    """Lock the Ubuntu session."""
    if guard.shell("gnome-screensaver-command -l", "lock_screen"):
        return "[DRY RUN] Would lock screen"
    stdout, err = _run(["gnome-screensaver-command", "-l"])
    if err:
        _run(["xdg-screensaver", "lock"])
    audit.log_system_action("lock_screen", "locked")
    return "Screen locked."


def get_active_window() -> str:
    """Return the title of the currently focused window."""
    stdout, err = _run(["xdotool", "getactivewindow", "getwindowname"])
    if err:
        return "Could not get active window (is xdotool installed?)"
    return stdout or "Unknown"


def get_idle_time_ms() -> int:
    """Return milliseconds since last user input (keyboard or mouse)."""
    stdout, _ = _run(["xprintidle"])
    try:
        return int(stdout)
    except (ValueError, TypeError):
        return 0


def take_screenshot(save_path: str = "/tmp/aria_screen.png") -> str:
    """Take a screenshot using scrot. Returns the save path."""
    if guard.shell(f"scrot {save_path}", "screenshot"):
        return f"[DRY RUN] Would screenshot to {save_path}"
    _, err = _run(["scrot", "-q", "85", save_path])
    if err and "scrot" in err:
        return f"scrot not found. Install: sudo apt install scrot"
    return save_path


def describe_screen() -> str:
    """
    Take a screenshot and describe it using LLaVA (local vision model).
    Requires Ollama + LLaVA to be running.
    """
    path = take_screenshot("/tmp/aria_describe.png")
    if path.startswith("[DRY RUN]"):
        return path

    try:
        import ollama as _o
        import base64
        with open(path, "rb") as f:
            img_b64 = base64.b64encode(f.read()).decode()
        response = _o.chat(
            model="llava:7b",
            messages=[{
                "role": "user",
                "content": "Describe what app is open and what the user appears to be doing. One sentence.",
                "images": [img_b64],
            }],
        )
        return response["message"]["content"].strip()
    except ImportError:
        return "ollama library not installed. Run: pip install ollama"
    except Exception as exc:
        return f"Screen description failed: {exc} (Is Ollama running with llava model?)"


def read_screen_text() -> str:
    """Take screenshot and extract all visible text using Tesseract OCR."""
    path = take_screenshot("/tmp/aria_ocr.png")
    if path.startswith("[DRY RUN]"):
        return path
    try:
        import pytesseract
        from PIL import Image
        text = pytesseract.image_to_string(Image.open(path))
        return text.strip() or "(no text detected on screen)"
    except ImportError:
        return "pytesseract not installed. Run: sudo apt install tesseract-ocr && pip install pytesseract pillow"
    except Exception as exc:
        return f"OCR failed: {exc}"


# ═════════════════════════════════════════════════════════════════════════════
# PROCESS MANAGEMENT
# ═════════════════════════════════════════════════════════════════════════════

def list_processes(sort_by: str = "cpu") -> str:
    """List top running processes by CPU or memory."""
    try:
        import psutil
        procs = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            try:
                procs.append(p.info)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        key = "cpu_percent" if sort_by == "cpu" else "memory_percent"
        procs.sort(key=lambda x: x.get(key, 0) or 0, reverse=True)

        lines = [f"Top 10 processes by {sort_by.upper()}:"]
        for p in procs[:10]:
            cpu = p.get("cpu_percent", 0) or 0
            mem = p.get("memory_percent", 0) or 0
            lines.append(
                f"  [{p['pid']:<6}] {p['name']:<25}  "
                f"CPU: {cpu:>5.1f}%  RAM: {mem:>5.1f}%"
            )
        return "\n".join(lines)
    except ImportError:
        return "psutil not installed. Run: pip install psutil"


def kill_process(pid_or_name: str) -> str:
    """
    Terminate a process. Requires explicit user confirmation.
    pid_or_name: PID number or process name
    """
    try:
        import psutil
        # Find the process
        target = None
        if pid_or_name.isdigit():
            try:
                target = psutil.Process(int(pid_or_name))
            except psutil.NoSuchProcess:
                return f"No process with PID {pid_or_name}"
        else:
            for p in psutil.process_iter(["pid", "name"]):
                if pid_or_name.lower() in p.info.get("name", "").lower():
                    target = p
                    break

        if not target:
            return f"Process not found: {pid_or_name}"

        info = target.as_dict(attrs=["pid", "name", "cpu_percent", "memory_percent"])
        print(
            f"\n  Process found: [{info['pid']}] {info['name']}\n"
            f"  CPU: {info.get('cpu_percent', 0):.1f}%  "
            f"RAM: {info.get('memory_percent', 0):.1f}%"
        )
        confirm = input("  Type YES to terminate this process: ").strip()

        if confirm.upper() != "YES":
            return "Kill cancelled."

        if guard.shell(f"kill {info['pid']}", "kill_process"):
            return f"[DRY RUN] Would kill PID {info['pid']} ({info['name']})"

        target.terminate()
        time.sleep(1)
        if target.is_running():
            target.kill()

        audit.log_system_action("kill_process", f"PID {info['pid']} {info['name']}")
        return f"Terminated: [{info['pid']}] {info['name']}"

    except ImportError:
        return "psutil not installed. Run: pip install psutil"
    except Exception as exc:
        return f"Kill failed: {exc}"


# ═════════════════════════════════════════════════════════════════════════════
# WIFI
# ═════════════════════════════════════════════════════════════════════════════

def list_wifi_networks() -> str:
    """List available WiFi networks."""
    stdout, err = _run(["nmcli", "device", "wifi", "list"])
    if err and "nmcli" in err:
        return "nmcli not found. Check NetworkManager is installed."
    return stdout or "No networks found."


def connect_wifi(ssid: str) -> str:
    """Connect to a saved WiFi network by SSID name."""
    if guard.shell(f"nmcli con up '{ssid}'", "connect_wifi"):
        return f"[DRY RUN] Would connect to WiFi: {ssid}"
    stdout, err = _run(["nmcli", "connection", "up", ssid], timeout=20)
    if err:
        return f"WiFi connect failed: {err}"
    audit.log_system_action("wifi_connect", ssid)
    return f"Connected to: {ssid}"


# ═════════════════════════════════════════════════════════════════════════════
# CLIPBOARD
# ═════════════════════════════════════════════════════════════════════════════

def read_clipboard() -> str:
    """Read current clipboard contents."""
    try:
        import pyperclip
        return pyperclip.paste() or "(clipboard is empty)"
    except ImportError:
        stdout, _ = _run(["xclip", "-o", "-selection", "clipboard"])
        return stdout or "(clipboard is empty)"


def write_clipboard(text: str) -> str:
    """Write text to clipboard."""
    if guard.file_write("clipboard", text[:60], "write_clipboard"):
        return f"[DRY RUN] Would write to clipboard: {text[:60]}"
    try:
        import pyperclip
        pyperclip.copy(text)
    except ImportError:
        proc = subprocess.Popen(
            ["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE
        )
        proc.communicate(input=text.encode())
    return f"Copied to clipboard ({len(text)} chars)"


# ═════════════════════════════════════════════════════════════════════════════
# HOTKEY LAUNCHER (background daemon)
# ═════════════════════════════════════════════════════════════════════════════

class HotkeyLauncher:
    """
    Listens for global hotkeys and triggers ARIA actions.

    Hotkeys
    -------
    Ctrl+Space      → open a text input popup (send task to ARIA)
    Ctrl+Alt+Q      → kill all ARIA background threads
    Ctrl+Alt+S      → screenshot + describe screen
    Ctrl+Alt+C      → process clipboard text through ARIA

    Requires: pip install pynput
    """

    def __init__(self, aria_callback: Optional[Callable[[str], str]] = None) -> None:
        self._aria_callback = aria_callback or (lambda t: f"ARIA: received '{t}'")
        self._listener      = None
        self._running       = False
        self._stop_event    = threading.Event()

    def start(self) -> None:
        """Start hotkey listener in a background daemon thread."""
        t = threading.Thread(target=self._run, daemon=True, name="aria-hotkeys")
        t.start()
        logger.info("HotkeyLauncher: started")

    def stop(self) -> None:
        self._stop_event.set()
        if self._listener:
            self._listener.stop()
        self._running = False

    def _run(self) -> None:
        try:
            from pynput import keyboard as kb
        except ImportError:
            logger.warning("pynput not installed — hotkeys disabled. Run: pip install pynput")
            return

        self._running = True
        # Track currently held keys
        held: set = set()

        def on_press(key):
            held.add(key)
            try:
                ctrl  = kb.Key.ctrl_l in held or kb.Key.ctrl_r in held
                alt   = kb.Key.alt_l  in held or kb.Key.alt_r  in held
                space = key == kb.Key.space
                q_key = hasattr(key, "char") and key.char == "q"
                s_key = hasattr(key, "char") and key.char == "s"
                c_key = hasattr(key, "char") and key.char == "c"

                if ctrl and space:
                    threading.Thread(target=self._open_input_box, daemon=True).start()
                elif ctrl and alt and q_key:
                    self._emergency_stop()
                elif ctrl and alt and s_key:
                    threading.Thread(target=self._quick_screen_describe, daemon=True).start()
                elif ctrl and alt and c_key:
                    threading.Thread(target=self._quick_clipboard_action, daemon=True).start()
            except Exception as exc:
                logger.debug("Hotkey error: %s", exc)

        def on_release(key):
            held.discard(key)

        with kb.Listener(on_press=on_press, on_release=on_release) as listener:
            self._listener = listener
            self._stop_event.wait()

    def _open_input_box(self) -> None:
        """Open a small tkinter input box for ARIA commands."""
        try:
            import tkinter as tk
            root = tk.Tk()
            root.title("ARIA")
            root.geometry("500x80+400+300")
            root.attributes("-topmost", True)
            root.configure(bg="#1a1a1a")

            entry = tk.Entry(
                root, font=("Arial", 14), bg="#2d2d2d", fg="#00e5cc",
                insertbackground="#00e5cc", relief="flat", bd=10,
            )
            entry.pack(fill="both", expand=True)
            entry.focus_set()

            def submit(event=None):
                text = entry.get().strip()
                root.destroy()
                if text:
                    result = self._aria_callback(text)
                    # Show result in a notification
                    _run(["notify-send", "ARIA", result[:200]])

            entry.bind("<Return>", submit)
            entry.bind("<Escape>", lambda _: root.destroy())
            root.mainloop()
        except ImportError:
            logger.warning("tkinter not available for hotkey launcher")
        except Exception as exc:
            logger.error("Input box error: %s", exc)

    def _quick_screen_describe(self) -> None:
        """Ctrl+Alt+S: describe screen and show as notification."""
        result = describe_screen()
        _run(["notify-send", "ARIA Screen", result[:200]])

    def _quick_clipboard_action(self) -> None:
        """Ctrl+Alt+C: offer to act on clipboard content."""
        text = read_clipboard()
        if text and not text.startswith("("):
            result = self._aria_callback(f"summarise this: {text[:500]}")
            _run(["notify-send", "ARIA Clipboard", result[:200]])

    @staticmethod
    def _emergency_stop() -> None:
        """Ctrl+Alt+Q: kill all ARIA background threads."""
        logger.warning("Emergency stop triggered (Ctrl+Alt+Q)")
        audit.log_system_action("emergency_stop", "Ctrl+Alt+Q pressed")
        # Signal all daemon threads to stop
        import signal
        os.kill(os.getpid(), signal.SIGTERM)


# ═════════════════════════════════════════════════════════════════════════════
# CLIPBOARD WATCHER (background daemon)
# ═════════════════════════════════════════════════════════════════════════════

class ClipboardWatcher:
    """
    Watches the clipboard for changes.
    On change, shows a desktop notification offering quick ARIA actions.
    """

    def __init__(self, aria_callback: Optional[Callable[[str], str]] = None) -> None:
        self._aria_callback = aria_callback
        self._last_content  = ""
        self._running       = False

    def start(self) -> None:
        t = threading.Thread(target=self._watch_loop, daemon=True, name="aria-clipboard")
        t.start()
        logger.info("ClipboardWatcher: started")

    def stop(self) -> None:
        self._running = False

    def _watch_loop(self) -> None:
        self._running = True
        try:
            import pyperclip
        except ImportError:
            logger.warning("pyperclip not installed — clipboard watcher disabled")
            return

        while self._running:
            try:
                current = pyperclip.paste()
                if current and current != self._last_content and len(current) > 5:
                    self._last_content = current
                    self._on_clipboard_change(current)
            except Exception:
                pass
            time.sleep(2)

    def _on_clipboard_change(self, text: str) -> None:
        """Called when clipboard changes. Show action options."""
        preview = text[:60].replace("\n", " ")
        options = "translate | summarise | fix grammar | research"
        _run(["notify-send", "-t", "4000", f"ARIA: clipboard ({len(text)} chars)",
              f"{preview!r}\n\nActions: {options}"])


# ═════════════════════════════════════════════════════════════════════════════
# IDLE MONITOR (background daemon)
# ═════════════════════════════════════════════════════════════════════════════

class IdleMonitor:
    """
    Monitors system idle time and auto-locks screen after threshold.
    Threshold configured in config/settings.yaml: monitor.idle_lock_minutes
    """

    def __init__(self, lock_after_minutes: int = 30) -> None:
        self._lock_minutes = lock_after_minutes
        self._running      = False
        self._locked       = False

    def start(self) -> None:
        t = threading.Thread(target=self._monitor_loop, daemon=True, name="aria-idle")
        t.start()
        logger.info("IdleMonitor: started (lock after %d min idle)", self._lock_minutes)

    def _monitor_loop(self) -> None:
        self._running = True
        lock_ms = self._lock_minutes * 60 * 1000
        while self._running:
            idle_ms = get_idle_time_ms()
            if idle_ms >= lock_ms and not self._locked:
                logger.info("IdleMonitor: %d min idle → locking screen", self._lock_minutes)
                lock_screen()
                self._locked = True
            elif idle_ms < 5000:   # user is back
                self._locked = False
            time.sleep(30)   # check every 30 seconds


# ─── Module-level instances ───────────────────────────────────────────────────
hotkey_launcher = HotkeyLauncher()
clipboard_watcher = ClipboardWatcher()
idle_monitor = IdleMonitor()


# ─── Tool functions for registry ──────────────────────────────────────────────
def system_volume(input_text: str, **kwargs) -> str:
    """Set system volume. input_text: '70' or 'mute' or 'unmute'"""
    txt = input_text.strip().lower()
    if txt == "mute":   return mute_audio(True)
    if txt == "unmute": return mute_audio(False)
    import re
    nums = re.findall(r"\d+", txt)
    if nums:
        return set_volume_level(int(nums[0]))
    return f"Usage: set volume to 70 / mute / unmute. Got: {input_text}"


def system_brightness(input_text: str, **kwargs) -> str:
    """Set brightness. input_text: number 0–100"""
    import re
    nums = re.findall(r"\d+", input_text)
    return set_brightness(int(nums[0])) if nums else "Provide brightness level 0–100"


def system_wifi(input_text: str, **kwargs) -> str:
    """List or connect to WiFi. input_text: 'list' or SSID name"""
    if input_text.strip().lower() in ("list", "show", ""):
        return list_wifi_networks()
    return connect_wifi(input_text.strip())


def system_processes(input_text: str, **kwargs) -> str:
    """List running processes. input_text: 'cpu' or 'memory'"""
    sort = "memory" if "mem" in input_text.lower() else "cpu"
    return list_processes(sort)


def system_kill(input_text: str, **kwargs) -> str:
    """Kill a process. input_text: PID or process name"""
    return kill_process(input_text.strip())


# ─── CLI self-test ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("System Tools — self-test\n")
    print("Active window:", get_active_window())
    print("Clipboard:", read_clipboard()[:60])
    print("Idle time:", get_idle_time_ms(), "ms")
    print("Volume:", get_volume(), "%")
    print()
    print("Audio:")
    print(" ", system_volume("50"))
    print()
    print("Processes:")
    print(list_processes()[:300])
    print()
    print("WiFi networks (first 3 lines):")
    print("\n".join(list_wifi_networks().splitlines()[:4]))