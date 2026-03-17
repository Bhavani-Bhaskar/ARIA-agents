"""
ARIA Dashboard
==============
Local web interface at http://localhost:5000
Password protected. Binds to 127.0.0.1 ONLY — never exposed to network.

Start it
--------
    python3 dashboard/app.py

Features
--------
  /          — Morning brief: weather, calendar, tasks, news
  /chat      — Full ARIA chat interface with WebSocket streaming
  /status    — Agent health, system stats, model status
  /history   — Task history with ratings and filters
  /memory    — Browse ChromaDB memories and preferences
  /learning  — Weekly stats: rating trends, top tools, failure rate

Requirements
------------
    pip install flask flask-login flask-socketio
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

logger = logging.getLogger("aria.dashboard")

_PROJECT = Path(__file__).parent.parent

try:
    from flask import Flask, request, jsonify, render_template_string, redirect, session, url_for
    from flask_socketio import SocketIO, emit
    FLASK_OK = True
except ImportError:
    FLASK_OK = False
    print("Flask not installed. Run: pip install flask flask-socketio")


# ─── HTML Templates ───────────────────────────────────────────────────────────
_LOGIN_HTML = """
<!DOCTYPE html><html>
<head><title>ARIA Login</title>
<style>
  body { background: #0d0d0d; color: #e0e0e0; font-family: 'Courier New', monospace;
         display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0; }
  .box { background: #1a1a1a; border: 1px solid #00e5cc33; padding: 2rem 2.5rem;
         border-radius: 8px; min-width: 320px; }
  h2 { color: #00e5cc; margin: 0 0 1.5rem; letter-spacing: 0.1em; }
  input { width: 100%; padding: 0.6rem 0.8rem; background: #252525; color: #e0e0e0;
          border: 1px solid #333; border-radius: 4px; font-size: 14px; box-sizing: border-box; }
  button { width: 100%; margin-top: 1rem; padding: 0.7rem; background: #00e5cc22;
           color: #00e5cc; border: 1px solid #00e5cc55; border-radius: 4px;
           cursor: pointer; font-size: 14px; letter-spacing: 0.05em; }
  button:hover { background: #00e5cc33; }
  .err { color: #ff6b6b; font-size: 12px; margin-top: 0.5rem; }
</style></head>
<body>
<div class="box">
  <h2>⬡ ARIA</h2>
  <form method="post">
    <input type="password" name="password" placeholder="Dashboard password" autofocus>
    <button type="submit">Enter</button>
    {% if error %}<p class="err">{{ error }}</p>{% endif %}
  </form>
</div>
</body></html>
"""

_BASE_HTML = """
<!DOCTYPE html><html>
<head><title>ARIA Dashboard</title>
<meta charset="utf-8">
<style>
  :root { --bg: #0d0d0d; --surface: #1a1a1a; --border: #2a2a2a;
          --teal: #00e5cc; --text: #e0e0e0; --muted: #888; --red: #ff6b6b; }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text); font-family: system-ui, sans-serif;
         font-size: 14px; display: flex; min-height: 100vh; }
  nav { width: 200px; background: var(--surface); border-right: 1px solid var(--border);
        padding: 1.5rem 1rem; display: flex; flex-direction: column; gap: 0.25rem; flex-shrink: 0; }
  nav h1 { color: var(--teal); font-size: 18px; font-weight: 700; letter-spacing: 0.1em;
            margin-bottom: 1.5rem; }
  nav a { color: var(--muted); text-decoration: none; padding: 0.5rem 0.75rem;
          border-radius: 4px; display: block; }
  nav a:hover, nav a.active { background: #00e5cc11; color: var(--teal); }
  main { flex: 1; padding: 2rem; overflow-y: auto; }
  h2 { color: var(--teal); font-size: 16px; margin-bottom: 1rem; font-weight: 500; }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: 6px;
          padding: 1rem 1.25rem; margin-bottom: 1rem; }
  .metric { display: inline-block; margin-right: 2rem; }
  .metric .val { font-size: 28px; font-weight: 700; color: var(--teal); }
  .metric .lbl { font-size: 11px; color: var(--muted); text-transform: uppercase; }
  #chat-box { height: 400px; overflow-y: auto; background: var(--bg); border: 1px solid var(--border);
              border-radius: 4px; padding: 1rem; margin-bottom: 0.75rem; }
  .msg { margin-bottom: 0.75rem; line-height: 1.6; }
  .msg.user { color: var(--teal); }
  .msg.aria  { color: var(--text); }
  .msg .role { font-size: 11px; color: var(--muted); margin-bottom: 0.2rem; }
  #input-row { display: flex; gap: 0.5rem; }
  #user-input { flex: 1; background: var(--surface); color: var(--text);
                border: 1px solid var(--border); border-radius: 4px;
                padding: 0.6rem 0.8rem; font-size: 14px; }
  button { background: #00e5cc22; color: var(--teal); border: 1px solid #00e5cc44;
           border-radius: 4px; padding: 0.6rem 1.2rem; cursor: pointer; font-size: 13px; }
  button:hover { background: #00e5cc33; }
  table { width: 100%; border-collapse: collapse; }
  th, td { padding: 0.5rem 0.75rem; text-align: left; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 500; font-size: 12px; text-transform: uppercase; }
  .badge { font-size: 11px; padding: 1px 7px; border-radius: 10px; }
  .badge-ok  { background: #00e5cc22; color: var(--teal); }
  .badge-err { background: #ff6b6b22; color: var(--red); }
  .plan { font-size: 12px; color: var(--muted); margin-bottom: 0.5rem; }
</style>
</head>
<body>
<nav>
  <h1>⬡ ARIA</h1>
  <a href="/"        class="{{ 'active' if page=='home'    else '' }}">Morning brief</a>
  <a href="/chat"    class="{{ 'active' if page=='chat'    else '' }}">Chat</a>
  <a href="/status"  class="{{ 'active' if page=='status'  else '' }}">Status</a>
  <a href="/history" class="{{ 'active' if page=='history' else '' }}">History</a>
  <a href="/memory"  class="{{ 'active' if page=='memory'  else '' }}">Memory</a>
  <a href="/learning"class="{{ 'active' if page=='learning'else '' }}">Learning</a>
  <div style="margin-top:auto">
    <a href="/logout" style="color:var(--muted);font-size:12px;">Logout</a>
  </div>
</nav>
<main>
{{ content }}
</main>
<script src="https://cdnjs.cloudflare.com/ajax/libs/socket.io/4.7.2/socket.io.min.js"></script>
<script>
const socket = io();
socket.on('aria_response', function(data) {
  const box = document.getElementById('chat-box');
  if (box) {
    const div = document.createElement('div');
    div.className = 'msg aria';
    div.innerHTML = '<div class="role">ARIA</div><div>' + data.text.replace(/\\n/g,'<br>') + '</div>';
    if (data.plan) {
      const plan = document.createElement('div');
      plan.className = 'plan';
      plan.textContent = '↳ ' + data.plan;
      div.prepend(plan);
    }
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }
});
function sendMessage() {
  const inp = document.getElementById('user-input');
  const text = inp.value.trim();
  if (!text) return;
  const box = document.getElementById('chat-box');
  const div = document.createElement('div');
  div.className = 'msg user';
  div.innerHTML = '<div class="role">You</div><div>' + text + '</div>';
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  socket.emit('user_message', {text: text});
  inp.value = '';
}
document.addEventListener('keydown', e => {
  if (e.key === 'Enter' && document.activeElement && document.activeElement.id === 'user-input') {
    sendMessage();
  }
});
</script>
</body></html>
"""


def _render(page: str, content: str) -> str:
    return _BASE_HTML.replace("{{ 'active' if page=='home'    else '' }}", "active" if page == "home"     else "").replace(
                               "{{ 'active' if page=='chat'    else '' }}", "active" if page == "chat"     else "").replace(
                               "{{ 'active' if page=='status'  else '' }}", "active" if page == "status"   else "").replace(
                               "{{ 'active' if page=='history' else '' }}", "active" if page == "history"  else "").replace(
                               "{{ 'active' if page=='memory'  else '' }}", "active" if page == "memory"   else "").replace(
                               "{{ 'active' if page=='learning'else '' }}", "active" if page == "learning" else "").replace(
                               "{{ content }}", content)


def create_app():
    if not FLASK_OK:
        return None, None

    app = Flask(__name__, template_folder=str(_PROJECT / "dashboard" / "templates"))
    app.secret_key = os.environ.get("DASHBOARD_PASSWORD", "aria-secret-key-change-this")
    socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")

    DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "aria")

    # ── Auth ──────────────────────────────────────────────────────────────────
    def require_auth():
        if not session.get("authenticated"):
            return redirect("/login")
        return None

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = ""
        if request.method == "POST":
            if request.form.get("password") == DASHBOARD_PASSWORD:
                session["authenticated"] = True
                return redirect("/")
            error = "Wrong password."
        return render_template_string(_LOGIN_HTML, error=error)

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect("/login")

    # ── Morning brief ─────────────────────────────────────────────────────────
    @app.route("/")
    def home():
        r = require_auth()
        if r: return r

        from memory.short_term import short_term
        stats = short_term.get_stats()

        content = f"""
        <h2>Morning brief</h2>
        <div class="card" style="display:flex;gap:3rem;flex-wrap:wrap;">
          <div class="metric"><div class="val">{stats['total']}</div><div class="lbl">Total tasks</div></div>
          <div class="metric"><div class="val">{stats['avg_rating']}</div><div class="lbl">Avg rating</div></div>
          <div class="metric"><div class="val">{stats['rated_count']}</div><div class="lbl">Rated</div></div>
        </div>
        <div class="card">
          <p style="color:var(--muted);font-size:12px;">
            Quick actions: open the Chat tab to talk to ARIA, or check Status for system health.
          </p>
          <div style="margin-top:1rem;display:flex;gap:0.75rem;flex-wrap:wrap;">
            <button onclick="window.location='/chat'">Open chat</button>
            <button onclick="window.location='/status'">System status</button>
            <button onclick="window.location='/history'">View history</button>
          </div>
        </div>
        """
        return _render("home", content)

    # ── Chat ──────────────────────────────────────────────────────────────────
    @app.route("/chat")
    def chat():
        r = require_auth()
        if r: return r

        content = """
        <h2>Chat with ARIA</h2>
        <div class="card" style="padding:0;">
          <div id="chat-box"></div>
          <div id="input-row" style="padding:0.75rem;border-top:1px solid var(--border);">
            <input id="user-input" type="text" placeholder="Ask ARIA anything..." autocomplete="off">
            <button onclick="sendMessage()">Send</button>
          </div>
        </div>
        """
        return _render("chat", content)

    @socketio.on("user_message")
    def handle_message(data):
        text = data.get("text", "").strip()
        if not text:
            return
        try:
            from aria import ARIA
            aria = ARIA()
            aria._load()
            plan = aria._planner.plan(text)
            plan_str = " → ".join(plan.tools) if plan.tools else "direct"
            result = aria.handle(text)
            emit("aria_response", {"text": result, "plan": plan_str})
        except Exception as exc:
            emit("aria_response", {"text": f"Error: {exc}", "plan": ""})

    # ── Status ────────────────────────────────────────────────────────────────
    @app.route("/status")
    def status():
        r = require_auth()
        if r: return r

        try:
            import psutil
            cpu  = f"{psutil.cpu_percent(interval=0.5):.1f}%"
            ram  = f"{psutil.virtual_memory().percent:.1f}%"
            disk = f"{psutil.disk_usage('/').percent:.1f}%"
            batt = psutil.sensors_battery()
            batt_str = f"{batt.percent:.0f}%" if batt else "N/A"
        except ImportError:
            cpu = ram = disk = batt_str = "N/A (pip install psutil)"

        try:
            import ollama as _o
            _o.list()
            ollama_status = '<span class="badge badge-ok">running</span>'
        except Exception:
            ollama_status = '<span class="badge badge-err">offline</span>'

        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        api_ok  = api_key and api_key != "your-key-here"
        api_status = '<span class="badge badge-ok">key set</span>' if api_ok else '<span class="badge badge-err">not set</span>'

        dry_val = os.environ.get("DRY_RUN", "true")
        dry_status = '<span class="badge badge-err">DRY RUN</span>' if dry_val == "true" else '<span class="badge badge-ok">LIVE</span>'

        content = f"""
        <h2>System status</h2>
        <div class="card">
          <table>
            <tr><th>Component</th><th>Status</th></tr>
            <tr><td>Ollama</td><td>{ollama_status}</td></tr>
            <tr><td>Claude API</td><td>{api_status}</td></tr>
            <tr><td>Mode</td><td>{dry_status}</td></tr>
          </table>
        </div>
        <div class="card">
          <table>
            <tr><th>Resource</th><th>Usage</th></tr>
            <tr><td>CPU</td><td>{cpu}</td></tr>
            <tr><td>RAM</td><td>{ram}</td></tr>
            <tr><td>Disk</td><td>{disk}</td></tr>
            <tr><td>Battery</td><td>{batt_str}</td></tr>
          </table>
        </div>
        """
        return _render("status", content)

    # ── History ───────────────────────────────────────────────────────────────
    @app.route("/history")
    def history():
        r = require_auth()
        if r: return r

        from memory.short_term import short_term
        tasks = short_term.get_recent(limit=30)

        rows = ""
        for t in tasks:
            rating_html = ""
            if t.get("rating"):
                stars = "★" * t["rating"] + "☆" * (5 - t["rating"])
                rating_html = f'<span style="color:#f0a500;font-size:11px;">{stars}</span>'
            tools = ", ".join(t.get("tools_used", [])) or "—"
            ts    = t.get("timestamp", "")[:16].replace("T", " ")
            rows += (
                f"<tr>"
                f"<td style='color:var(--muted);font-size:12px;'>{ts}</td>"
                f"<td>{t['user_input'][:60]}</td>"
                f"<td style='font-size:12px;color:var(--muted);'>{tools}</td>"
                f"<td>{rating_html}</td>"
                f"</tr>"
            )

        content = f"""
        <h2>Task history ({len(tasks)} recent)</h2>
        <div class="card" style="padding:0;overflow-x:auto;">
          <table>
            <tr><th>Time</th><th>Request</th><th>Tools</th><th>Rating</th></tr>
            {rows}
          </table>
        </div>
        """
        return _render("history", content)

    # ── Memory ────────────────────────────────────────────────────────────────
    @app.route("/memory")
    def memory():
        r = require_auth()
        if r: return r

        from memory.long_term  import long_term
        from memory.short_term import short_term
        lt_stats = long_term.collection_stats()
        st_stats = short_term.get_stats()
        prefs    = long_term.get_preferences("general", top_k=5)

        pref_html = "".join(
            f"<li style='margin-bottom:0.5rem;color:var(--muted);'>{p[:120]}</li>"
            for p in prefs
        ) or "<li>No preferences learned yet.</li>"

        content = f"""
        <h2>Memory</h2>
        <div class="card">
          <div class="metric"><div class="val">{st_stats['total']}</div><div class="lbl">Short-term tasks</div></div>
          <div class="metric"><div class="val">{sum(lt_stats.values())}</div><div class="lbl">Long-term memories</div></div>
          <div class="metric"><div class="val">{st_stats['avg_rating']}</div><div class="lbl">Avg rating</div></div>
        </div>
        <div class="card">
          <h3 style="font-size:13px;color:var(--muted);margin-bottom:0.75rem;">Long-term collections</h3>
          <table>
            <tr><th>Collection</th><th>Count</th></tr>
            {''.join(f'<tr><td>{k}</td><td>{v}</td></tr>' for k,v in lt_stats.items())}
          </table>
        </div>
        <div class="card">
          <h3 style="font-size:13px;color:var(--muted);margin-bottom:0.75rem;">Learned preferences</h3>
          <ul style="padding-left:1.25rem;">{pref_html}</ul>
        </div>
        """
        return _render("memory", content)

    # ── Learning ──────────────────────────────────────────────────────────────
    @app.route("/learning")
    def learning():
        r = require_auth()
        if r: return r

        from memory.short_term import short_term
        stats = short_term.get_stats()
        low   = short_term.get_low_rated(max_rating=2, limit=5)

        low_html = ""
        for t in low:
            low_html += (
                f"<tr><td style='color:var(--muted);font-size:12px;'>{t.get('timestamp','')[:10]}</td>"
                f"<td>{t['user_input'][:70]}</td>"
                f"<td><span style='color:var(--red);'>{'★'*t['rating']}☆☆☆☆☆'[t['rating']:]</span></td></tr>"
            )

        suggestions_path = _PROJECT / "skills" / "improvement_suggestions.md"
        suggestions_text = ""
        if suggestions_path.exists():
            suggestions_text = suggestions_path.read_text()[:1000]

        content = f"""
        <h2>Learning dashboard</h2>
        <div class="card">
          <div class="metric"><div class="val">{stats['avg_rating']}</div><div class="lbl">Avg rating</div></div>
          <div class="metric"><div class="val">{stats['rated_count']}</div><div class="lbl">Rated tasks</div></div>
        </div>
        <div class="card">
          <h3 style="font-size:13px;color:var(--muted);margin-bottom:0.75rem;">Recent failures (rated ≤ 2)</h3>
          <table><tr><th>Date</th><th>Request</th><th>Rating</th></tr>{low_html or '<tr><td colspan=3 style="color:var(--muted)">No failures recently</td></tr>'}</table>
        </div>
        {f'<div class="card"><h3 style="font-size:13px;color:var(--muted);margin-bottom:0.75rem;">Latest improvement suggestions</h3><pre style="font-size:12px;white-space:pre-wrap;color:var(--muted);">{suggestions_text}</pre></div>' if suggestions_text else ''}
        <div class="card">
          <p style="color:var(--muted);font-size:12px;margin-bottom:1rem;">
            Run the weekly review to analyse failures and get improvement suggestions.
          </p>
          <button onclick="fetch('/api/run-review').then(r=>r.json()).then(d=>alert(d.message))">
            Run weekly review now
          </button>
        </div>
        """
        return _render("learning", content)

    @app.route("/api/run-review")
    def api_run_review():
        r = require_auth()
        if r: return jsonify({"error": "not authenticated"})
        try:
            from learning.weekly_review import run_review
            import threading
            threading.Thread(target=run_review, daemon=True).start()
            return jsonify({"message": "Weekly review started. Check skills/improvement_suggestions.md in a minute."})
        except Exception as exc:
            return jsonify({"message": f"Error: {exc}"})

    return app, socketio


def main():
    if not FLASK_OK:
        print("Flask not installed. Run: pip install flask flask-socketio")
        return

    app, socketio = create_app()

    host = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
    port = int(os.environ.get("DASHBOARD_PORT", "5000"))

    print(f"\n  ARIA Dashboard starting...")
    print(f"  URL     : http://{host}:{port}")
    print(f"  Password: set DASHBOARD_PASSWORD in .env")
    print(f"  Mode    : {'DRY RUN' if os.environ.get('DRY_RUN','true')=='true' else 'LIVE'}\n")
    print(f"  WARNING : Dashboard is bound to {host} only.")
    print(f"            Never change host to 0.0.0.0 — that exposes it to your network.\n")

    socketio.run(app, host=host, port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()