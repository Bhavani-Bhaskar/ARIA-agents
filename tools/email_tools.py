"""
ARIA Email Tools
================
Full Gmail integration via Google API.
OAuth token stored locally — never leaves your machine.

Setup (one-time)
----------------
1. Go to console.cloud.google.com
2. Create project → Enable Gmail API
3. Create OAuth 2.0 credentials (Desktop app type)
4. Download credentials.json → put in config/google_credentials.json
5. Run: python3 tools/email_tools.py --auth
   (opens browser once for login, saves token.json)

After that, everything works offline using the saved token.

Usage
-----
    from tools.email_tools import email

    emails = email.read_inbox(limit=5)
    email.send("to@example.com", "Subject", "Body text")
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent.parent))

from security.dry_run       import guard
from security.privacy_guard import guard as privacy_guard
from security.audit_logger  import audit

logger = logging.getLogger("aria.email_tools")

_PROJECT    = Path(__file__).parent.parent
_CREDS_PATH = _PROJECT / "config" / "google_credentials.json"
_TOKEN_PATH = _PROJECT / "config" / "gmail_token.json"

_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",  # read + send + label
]


# ═════════════════════════════════════════════════════════════════════════════
class GmailClient:
    """
    Wraps the Gmail API. Handles OAuth flow automatically.
    Token is refreshed silently when expired.
    """

    def __init__(self) -> None:
        self._service = None

    def _get_service(self):
        """Build and return the Gmail API service object. Opens browser on first run."""
        if self._service:
            return self._service
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError:
            raise RuntimeError(
                "Google API libraries not installed.\n"
                "Run:  pip install google-api-python-client "
                "google-auth-httplib2 google-auth-oauthlib"
            )

        creds = None
        if _TOKEN_PATH.exists():
            creds = Credentials.from_authorized_user_file(str(_TOKEN_PATH), _SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not _CREDS_PATH.exists():
                    raise FileNotFoundError(
                        f"Gmail credentials not found at {_CREDS_PATH}\n"
                        "Download from Google Cloud Console → APIs & Services → Credentials"
                    )
                flow  = InstalledAppFlow.from_client_secrets_file(str(_CREDS_PATH), _SCOPES)
                creds = flow.run_local_server(port=0)
            _TOKEN_PATH.write_text(creds.to_json())

        self._service = build("gmail", "v1", credentials=creds)
        logger.info("GmailClient: authenticated")
        return self._service

    # ── Read ──────────────────────────────────────────────────────────────────
    def read_inbox(self, limit: int = 10, unread_only: bool = True) -> list[dict]:
        """
        Fetch recent emails from inbox.

        Returns list of dicts:
            {id, from, subject, date, snippet, body_preview}
        """
        svc = self._get_service()
        query = "in:inbox is:unread" if unread_only else "in:inbox"

        results = svc.users().messages().list(
            userId="me", q=query, maxResults=limit
        ).execute()

        messages = results.get("messages", [])
        emails = []
        for msg_ref in messages:
            try:
                msg  = svc.users().messages().get(
                    userId="me", id=msg_ref["id"], format="full"
                ).execute()
                parsed = self._parse_message(msg)
                emails.append(parsed)
            except Exception as exc:
                logger.warning("Could not fetch message %s: %s", msg_ref["id"], exc)

        return emails

    def get_email(self, message_id: str) -> dict:
        """Fetch a single email by its ID."""
        svc = self._get_service()
        msg = svc.users().messages().get(
            userId="me", id=message_id, format="full"
        ).execute()
        return self._parse_message(msg)

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Search emails with Gmail search syntax."""
        svc = self._get_service()
        results = svc.users().messages().list(
            userId="me", q=query, maxResults=limit
        ).execute()
        messages = results.get("messages", [])
        return [self.get_email(m["id"]) for m in messages[:limit]]

    # ── Send ──────────────────────────────────────────────────────────────────
    def send(self, to: str, subject: str, body: str) -> str:
        """
        Send an email.
        Always shows preview and waits for confirmation before sending.
        """
        # Privacy check — don't include PII in the log
        safe, reason = privacy_guard.check_payload(body)
        if not safe:
            raise PermissionError(f"Privacy guard blocked email body: {reason}")

        # Show preview
        print(f"\n  {'─'*50}")
        print(f"  TO      : {to}")
        print(f"  SUBJECT : {subject}")
        print(f"  BODY    :\n{self._indent(body)}")
        print(f"  {'─'*50}")

        if guard.api_call(f"Gmail send to {to}", "send_email"):
            return f"[DRY RUN] Would send email to {to}"

        confirm = input("  Send this email? (type YES to confirm): ").strip()
        if confirm.upper() != "YES":
            return "Email cancelled."

        svc = self._get_service()
        mime = MIMEMultipart("alternative")
        mime["to"]      = to
        mime["subject"] = subject
        mime.attach(MIMEText(body, "plain"))

        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        svc.users().messages().send(
            userId="me", body={"raw": raw}
        ).execute()

        audit.log("send_email", f"to={to} subject={subject[:40]}", "sent", "none", 0)
        return f"Email sent to {to}"

    def reply(self, message_id: str, body: str) -> str:
        """Reply to an email thread."""
        original = self.get_email(message_id)
        to      = original.get("from", "")
        subject = "Re: " + original.get("subject", "")
        thread_id = original.get("thread_id", "")

        print(f"\n  Replying to: {to}")
        print(f"  Original   : {original.get('subject', '')}")

        safe, reason = privacy_guard.check_payload(body)
        if not safe:
            raise PermissionError(f"Privacy guard: {reason}")

        if guard.api_call(f"Gmail reply to {to}", "reply_email"):
            return f"[DRY RUN] Would reply to {to}"

        confirm = input(f"  Send reply? (type YES): ").strip()
        if confirm.upper() != "YES":
            return "Reply cancelled."

        svc = self._get_service()
        mime = MIMEMultipart("alternative")
        mime["to"]         = to
        mime["subject"]    = subject
        mime["In-Reply-To"] = message_id
        mime["References"]  = message_id
        mime.attach(MIMEText(body, "plain"))

        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        svc.users().messages().send(
            userId="me", body={"raw": raw, "threadId": thread_id}
        ).execute()

        return f"Reply sent to {to}"

    # ── Labels ────────────────────────────────────────────────────────────────
    def apply_label(self, message_id: str, label_name: str) -> str:
        """Apply a Gmail label. Creates label if it doesn't exist."""
        svc = self._get_service()
        # Find or create label
        labels_resp = svc.users().labels().list(userId="me").execute()
        labels = labels_resp.get("labels", [])
        label_id = None
        for lbl in labels:
            if lbl["name"].lower() == label_name.lower():
                label_id = lbl["id"]
                break

        if not label_id:
            new_label = svc.users().labels().create(
                userId="me", body={"name": label_name}
            ).execute()
            label_id = new_label["id"]
            logger.info("Created new Gmail label: %s", label_name)

        svc.users().messages().modify(
            userId="me", id=message_id,
            body={"addLabelIds": [label_id]}
        ).execute()
        return f"Label '{label_name}' applied to message"

    def mark_read(self, message_id: str) -> str:
        """Mark an email as read."""
        svc = self._get_service()
        svc.users().messages().modify(
            userId="me", id=message_id,
            body={"removeLabelIds": ["UNREAD"]}
        ).execute()
        return "Marked as read."

    # ── Newsletter digest ─────────────────────────────────────────────────────
    def newsletter_digest(self, max_emails: int = 10) -> str:
        """
        Find all newsletter emails received today.
        Returns a Qwen2.5-summarised digest.
        """
        import datetime
        today = datetime.date.today()
        query = (
            f"after:{today.strftime('%Y/%m/%d')} "
            f"(from:newsletter OR from:substack OR from:medium OR "
            f"from:digest OR subject:newsletter)"
        )
        newsletters = self.search(query, limit=max_emails)
        if not newsletters:
            return "No newsletters found today."

        summaries = []
        for n in newsletters:
            body    = n.get("body_preview", n.get("snippet", ""))[:800]
            subject = n.get("subject", "No subject")
            sender  = n.get("from", "Unknown")
            # Use Ollama locally — no API cost
            try:
                import ollama as _o
                resp = _o.chat(
                    model="qwen2.5:7b-instruct-q4_K_M",
                    messages=[{
                        "role": "user",
                        "content": f"Summarise this newsletter in 2 sentences:\n{body}"
                    }],
                    options={"temperature": 0.3, "num_predict": 100},
                )
                summary = resp["message"]["content"].strip()
            except Exception:
                summary = body[:150] + "..."
            summaries.append(f"  [{sender}] {subject}\n  {summary}")

        return f"Newsletter digest ({len(summaries)} emails):\n\n" + "\n\n".join(summaries)

    # ── Helpers ───────────────────────────────────────────────────────────────
    @staticmethod
    def _parse_message(msg: dict) -> dict:
        headers = {h["name"]: h["value"] for h in msg["payload"].get("headers", [])}
        body    = ""
        # Extract body (handles multipart)
        def get_body(payload):
            if payload.get("body", {}).get("data"):
                raw = payload["body"]["data"]
                return base64.urlsafe_b64decode(raw).decode("utf-8", errors="replace")
            for part in payload.get("parts", []):
                if part.get("mimeType") == "text/plain":
                    raw = part.get("body", {}).get("data", "")
                    if raw:
                        return base64.urlsafe_b64decode(raw).decode("utf-8", errors="replace")
            return ""

        body = get_body(msg["payload"])
        # Remove quoted text (lines starting with >)
        body_lines = [l for l in body.splitlines() if not l.startswith(">")]
        clean_body = "\n".join(body_lines).strip()

        return {
            "id":           msg["id"],
            "thread_id":    msg.get("threadId", ""),
            "from":         headers.get("From",    ""),
            "to":           headers.get("To",      ""),
            "subject":      headers.get("Subject", "(no subject)"),
            "date":         headers.get("Date",    ""),
            "snippet":      msg.get("snippet", "")[:200],
            "body_preview": clean_body[:1000],
            "labels":       msg.get("labelIds", []),
        }

    @staticmethod
    def _indent(text: str, prefix: str = "    ") -> str:
        return "\n".join(prefix + line for line in text.splitlines())


# ─── Module singleton ─────────────────────────────────────────────────────────
email = GmailClient()


# ─── Tool functions for registry ──────────────────────────────────────────────
def read_email(input_text: str = "", **kwargs) -> str:
    """Read recent Gmail inbox. input_text: optional limit number."""
    try:
        limit = int(re.findall(r"\d+", input_text)[0]) if re.findall(r"\d+", input_text) else 5
    except Exception:
        limit = 5
    try:
        emails = email.read_inbox(limit=limit)
        if not emails:
            return "No unread emails."
        lines = [f"Unread emails ({len(emails)}):"]
        for i, e in enumerate(emails, 1):
            lines.append(
                f"\n  [{i}] From   : {e['from']}\n"
                f"       Subject: {e['subject']}\n"
                f"       Date   : {e['date'][:20]}\n"
                f"       Snippet: {e['snippet'][:100]}"
            )
        return "\n".join(lines)
    except FileNotFoundError as exc:
        return str(exc)
    except Exception as exc:
        return f"Could not read email: {exc}"


def send_email(input_text: str, **kwargs) -> str:
    """
    Send an email.
    Format: TO: email\nSUBJECT: subject\nBODY: body text
    """
    # Parse the structured format
    to_match      = re.search(r"TO:\s*(.+)", input_text, re.IGNORECASE)
    subject_match = re.search(r"SUBJECT:\s*(.+)", input_text, re.IGNORECASE)
    body_match    = re.search(r"BODY:\s*(.+)", input_text, re.IGNORECASE | re.DOTALL)

    if not to_match:
        return "Format: TO: email@example.com\nSUBJECT: Subject here\nBODY: Body text"

    to      = to_match.group(1).strip()
    subject = subject_match.group(1).strip() if subject_match else "Message from ARIA"
    body    = body_match.group(1).strip() if body_match else input_text

    try:
        return email.send(to, subject, body)
    except FileNotFoundError as exc:
        return str(exc)
    except Exception as exc:
        return f"Send failed: {exc}"


def newsletter_digest(input_text: str = "", **kwargs) -> str:
    """Fetch and summarise today's newsletter emails."""
    try:
        return email.newsletter_digest()
    except Exception as exc:
        return f"Newsletter digest failed: {exc}"


# ─── CLI auth helper ──────────────────────────────────────────────────────────
if __name__ == "__main__":
    if "--auth" in sys.argv:
        print("Starting Gmail OAuth flow...")
        print(f"Looking for credentials at: {_CREDS_PATH}")
        try:
            svc = email._get_service()
            profile = svc.users().getProfile(userId="me").execute()
            print(f"\n✓ Authenticated as: {profile.get('emailAddress')}")
            print(f"  Token saved to: {_TOKEN_PATH}")
        except Exception as exc:
            print(f"Auth failed: {exc}")
    else:
        print("Gmail Tools")
        print(f"Credentials: {_CREDS_PATH}  (exists: {_CREDS_PATH.exists()})")
        print(f"Token:       {_TOKEN_PATH}  (exists: {_TOKEN_PATH.exists()})")
        print()
        print("To authenticate: python3 tools/email_tools.py --auth")
        print("Then in ARIA: read my emails / send email to X")