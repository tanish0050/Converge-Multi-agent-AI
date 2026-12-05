"""Local browser interface for the agent team."""

import json
import base64
import hashlib
import hmac
import html
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from contextlib import closing
from email.message import EmailMessage
from email.utils import parseaddr
from io import BytesIO
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token
import pymupdf

from .llm import ProviderError
from .orchestrator import run_task

ROOT = Path(__file__).resolve().parent
TEAM_ROLES = ("Planner", "Researcher", "Reviewer", "Editor")
GOOGLE_SCOPES = "openid email profile https://www.googleapis.com/auth/drive.file"
SESSION_COOKIE = "converge_session"
OAUTH_STATE_COOKIE = "converge_oauth_state"
SESSION_TTL = 7 * 24 * 60 * 60
EMAIL_OTP_TTL = 10 * 60
EMAIL_OTP_SEND_WINDOW = 15 * 60
EMAIL_OTP_SEND_LIMIT = 3
EMAIL_OTP_IP_SEND_LIMIT = 10
EMAIL_OTP_MAX_ATTEMPTS = 5
MAX_PDF_BYTES = 8_000_000
MAX_PDF_EXPORT_CHARS = 60_000
logger = logging.getLogger(__name__)
sessions: dict[str, dict] = {}
pending_oauth: dict[str, dict] = {}
session_lock = threading.Lock()
pending_email_otps: dict[str, dict] = {}
email_otp_sends: dict[str, deque[float]] = defaultdict(deque)
email_otp_lock = threading.Lock()
EMAIL_PATTERN = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,253}\.[^@\s]{2,63}$")
EMAIL_OTP_HASH_KEY = secrets.token_bytes(32)


class GoogleIntegrationError(RuntimeError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _google_settings() -> tuple[str, str, str] | None:
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
    if not client_id or not client_secret or not redirect_uri:
        return None
    parsed = urlsplit(redirect_uri)
    local_http = (
        parsed.scheme == "http"
        and parsed.hostname in ("localhost", "127.0.0.1")
        and not os.getenv("RENDER_EXTERNAL_URL")
    )
    if parsed.scheme != "https" and not local_http:
        return None
    if parsed.path != "/auth/google/callback" or parsed.query or parsed.fragment:
        return None
    return client_id, client_secret, redirect_uri


def _google_picker_config() -> tuple[str, str] | None:
    api_key = os.getenv("GOOGLE_PICKER_API_KEY", "").strip()
    app_id = os.getenv("GOOGLE_PICKER_APP_ID", "").strip()
    if not api_key or not app_id.isdigit():
        return None
    return api_key, app_id


def _database_path() -> Path:
    return Path(os.getenv("CONVERGE_DB_PATH", str(ROOT.parent / "data" / "converge.sqlite3")))


def _ensure_account_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            google_sub TEXT PRIMARY KEY,
            email TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS accounts (
            email TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        INSERT OR IGNORE INTO accounts (email, name, created_at)
        SELECT lower(email), '', created_at FROM users
        """
    )


def _register_account(connection: sqlite3.Connection, email: str, name: str) -> bool:
    result = connection.execute(
        "INSERT OR IGNORE INTO accounts (email, name, created_at) VALUES (?, ?, ?)",
        (email, name, str(int(time.time()))),
    )
    if name:
        connection.execute("UPDATE accounts SET name = ? WHERE email = ?", (name, email))
    return result.rowcount == 1


def _register_google_user(subject: str, email: str, name: str = "") -> bool:
    email = email.strip().lower()
    database_path = _database_path()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database_path, timeout=10)) as connection:
        with connection:
            _ensure_account_tables(connection)
            existing = connection.execute(
                "SELECT 1 FROM users WHERE google_sub = ?",
                (subject,),
            ).fetchone()
            if existing:
                connection.execute("UPDATE users SET email = ? WHERE google_sub = ?", (email, subject))
            else:
                connection.execute(
                    "INSERT INTO users (google_sub, email, created_at) VALUES (?, ?, ?)",
                    (subject, email, str(int(time.time()))),
                )
            return _register_account(connection, email, name.strip()[:80])


def _register_email_user(email: str, name: str) -> bool:
    database_path = _database_path()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database_path, timeout=10)) as connection:
        with connection:
            _ensure_account_tables(connection)
            return _register_account(connection, email.strip().lower(), name.strip()[:80])


def _email_otp_is_configured() -> bool:
    return all(os.getenv(key, "").strip() for key in (
        "BREVO_API_KEY",
        "WELCOME_EMAIL_FROM",
    ))


def _email_layout(preheader: str, content: str) -> str:
    return (
        "<!doctype html><html><body style=\"margin:0;padding:0;background:#f4f0e7;"
        "font-family:Arial,Helvetica,sans-serif;color:#252923\">"
        f"<div style=\"display:none;max-height:0;overflow:hidden;opacity:0\">{html.escape(preheader)}</div>"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" "
        "style=\"background:#f4f0e7;padding:28px 12px\"><tr><td align=\"center\">"
        "<table role=\"presentation\" width=\"600\" cellpadding=\"0\" cellspacing=\"0\" "
        "style=\"width:100%;max-width:600px;background:#fffdf8;border:1px solid #ded7ca;"
        "border-radius:12px;overflow:hidden\">"
        "<tr><td style=\"padding:22px 30px;border-bottom:1px solid #e8e1d6\">"
        "<table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\"><tr>"
        "<td width=\"40\" height=\"40\" align=\"center\" valign=\"middle\" "
        "style=\"width:40px;height:40px;border-radius:50%;background:#b54330;color:#ffffff;"
        "font-family:Georgia,serif;font-size:24px;font-weight:bold\">C</td>"
        "<td style=\"padding-left:12px;color:#292d26;font-family:Georgia,serif;"
        "font-size:22px;font-weight:bold\">Converge"
        "<div style=\"padding-top:3px;color:#858176;font-family:Arial,sans-serif;"
        "font-size:9px;font-weight:normal;letter-spacing:1.6px\">YOUR MULTI-AGENT WORKSPACE</div>"
        "</td></tr></table></td></tr>"
        f"<tr><td style=\"padding:30px\">{content}</td></tr>"
        "<tr><td style=\"padding:18px 30px;border-top:1px solid #e8e1d6;color:#858176;"
        "font-size:11px;line-height:1.6\">Four perspectives. One clearer direction."
        "<br>You're receiving this because you signed in to Converge.</td></tr>"
        "</table></td></tr></table></body></html>"
    )


def _send_email_message(message: EmailMessage) -> bool | None:
    api_key = os.getenv("BREVO_API_KEY", "").strip()
    sender = os.getenv("WELCOME_EMAIL_FROM", "").strip()
    if not all((api_key, sender)):
        return None
    try:
        _, sender_address = parseaddr(sender)
        if not sender_address:
            raise ValueError("WELCOME_EMAIL_FROM must contain a valid email address.")
        _, recipient_address = parseaddr(str(message.get("To", "")))
        if not recipient_address:
            raise ValueError("Email message must have a valid recipient.")
        text_part = message.get_body(preferencelist=("plain",))
        html_part = message.get_body(preferencelist=("html",))
        payload = {
            "sender": {"name": "Converge", "email": sender_address},
            "to": [{"email": recipient_address}],
            "subject": str(message.get("Subject", "")),
        }
        if text_part is not None:
            payload["textContent"] = text_part.get_content()
        if html_part is not None:
            payload["htmlContent"] = html_part.get_content()
        request = urllib.request.Request(
            "https://api.brevo.com/v3/smtp/email",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "accept": "application/json",
                "api-key": api_key,
                "content-type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=12):
            pass
        return True
    except urllib.error.HTTPError as exc:
        logger.warning("Converge email API rejected the request (HTTP %s).", exc.code)
        return False
    except (OSError, ValueError) as exc:
        logger.warning("Converge email could not be sent (%s).", type(exc).__name__)
        return False


def _send_email_login_code(email: str, code: str) -> bool | None:
    message = EmailMessage()
    message["Subject"] = "Your Converge sign-in code"
    message["To"] = email
    message.set_content(
        "Your Converge sign-in code is " + code + ".\n\n"
        "Enter this code on the sign-in page to access your workspace. "
        "It expires in 10 minutes. If you did not request it, you can ignore this email.\n"
    )
    safe_code = html.escape(code)
    content = (
        "<p style=\"margin:0 0 9px;color:#b54330;font-size:10px;font-weight:bold;"
        "letter-spacing:1.5px\">SECURE SIGN-IN</p>"
        "<h1 style=\"margin:0 0 12px;color:#252923;font-family:Georgia,serif;"
        "font-size:30px;font-weight:normal;line-height:1.2\">Your code is ready.</h1>"
        "<p style=\"margin:0 0 22px;color:#65685f;font-size:14px;line-height:1.7\">"
        "Enter this one-time code on Converge to continue to your workspace.</p>"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\">"
        "<tr><td align=\"center\" style=\"padding:18px 12px;border:1px solid #e7d9ca;"
        "border-radius:9px;background:#f8f2e9\">"
        f"<span style=\"color:#9e3f30;font-family:Arial,Helvetica,sans-serif;font-size:34px;"
        f"font-weight:bold;letter-spacing:10px\">{safe_code}</span></td></tr></table>"
        "<p style=\"margin:18px 0 0;color:#65685f;font-size:13px;line-height:1.7\">"
        "<strong style=\"color:#252923\">Expires in 10 minutes.</strong> "
        "For your security, never share this code with anyone.</p>"
        "<p style=\"margin:16px 0 0;padding-top:14px;border-top:1px solid #e8e1d6;"
        "color:#858176;font-size:12px;line-height:1.6\">If you did not request a sign-in code, "
        "you can safely ignore this message.</p>"
    )
    message.add_alternative(
        _email_layout("Your secure Converge sign-in code expires in 10 minutes.", content),
        subtype="html",
    )
    return _send_email_message(message)


def _send_welcome_email(email: str, name: str) -> bool | None:
    display_name = name.strip() or "there"
    message = EmailMessage()
    message["Subject"] = "Welcome to Converge"
    message["To"] = email
    public_url = os.getenv("CONVERGE_PUBLIC_URL", "").strip().rstrip("/")
    if not public_url:
        redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "")
        parsed_redirect = urlsplit(redirect_uri)
        public_url = f"{parsed_redirect.scheme}://{parsed_redirect.netloc}" if parsed_redirect.netloc else "http://localhost:8000"
    message.set_content(
        f"Hi {display_name},\n\n"
        "Thanks for trying Converge. Your workspace is ready.\n\n"
        "Meet your team: Planner, Researcher, Reviewer, and Editor. Ask a question, add a PDF or image, "
        "and get a clear answer you can explore with follow-up questions.\n\n"
        f"Open your workspace: {public_url}\n\n"
        "Your recent work is saved in this browser for your next visit.\n\n"
        "— The Converge team\n"
    )
    safe_name = html.escape(display_name)
    safe_url = html.escape(public_url, quote=True)
    content = (
        "<p style=\"margin:0 0 9px;color:#b54330;font-size:10px;font-weight:bold;"
        "letter-spacing:1.5px\">YOUR WORKSPACE IS READY</p>"
        f"<h1 style=\"margin:0 0 13px;color:#252923;font-family:Georgia,serif;"
        f"font-size:30px;font-weight:normal;line-height:1.2\">Welcome, {safe_name}.</h1>"
        "<p style=\"margin:0 0 22px;color:#65685f;font-size:14px;line-height:1.7\">"
        "Bring a question, a decision, or a document. Converge's specialist team will help "
        "you shape it into a clearer next step.</p>"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" "
        "style=\"margin:0 0 24px\"><tr>"
        "<td width=\"50%\" valign=\"top\" style=\"padding:12px;border:1px solid #e8e1d6;"
        "background:#faf7f0\"><span style=\"color:#b54330;font-size:10px;font-weight:bold;"
        "letter-spacing:1px\">01 / FRAME</span><br><strong style=\"display:block;margin-top:5px;"
        "color:#292d26;font-size:13px\">Planner</strong><span style=\"color:#77766d;"
        "font-size:11px;line-height:1.5\">Sets goals and a practical direction.</span></td>"
        "<td width=\"50%\" valign=\"top\" style=\"padding:12px;border:1px solid #e8e1d6;"
        "background:#fffdf8\"><span style=\"color:#b54330;font-size:10px;font-weight:bold;"
        "letter-spacing:1px\">02 / EXPLORE</span><br><strong style=\"display:block;margin-top:5px;"
        "color:#292d26;font-size:13px\">Researcher</strong><span style=\"color:#77766d;"
        "font-size:11px;line-height:1.5\">Finds useful details in your brief.</span></td>"
        "</tr><tr>"
        "<td width=\"50%\" valign=\"top\" style=\"padding:12px;border:1px solid #e8e1d6;"
        "background:#fffdf8\"><span style=\"color:#b54330;font-size:10px;font-weight:bold;"
        "letter-spacing:1px\">03 / CHALLENGE</span><br><strong style=\"display:block;margin-top:5px;"
        "color:#292d26;font-size:13px\">Reviewer</strong><span style=\"color:#77766d;"
        "font-size:11px;line-height:1.5\">Checks assumptions and possible gaps.</span></td>"
        "<td width=\"50%\" valign=\"top\" style=\"padding:12px;border:1px solid #e8e1d6;"
        "background:#faf7f0\"><span style=\"color:#b54330;font-size:10px;font-weight:bold;"
        "letter-spacing:1px\">04 / CLARIFY</span><br><strong style=\"display:block;margin-top:5px;"
        "color:#292d26;font-size:13px\">Editor</strong><span style=\"color:#77766d;"
        "font-size:11px;line-height:1.5\">Brings the team's thinking together.</span></td>"
        "</tr></table>"
        "<table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\" style=\"margin:0 0 20px\">"
        "<tr><td align=\"center\" style=\"border-radius:5px;background:#b54330\">"
        f"<a href=\"{safe_url}\" style=\"display:inline-block;padding:13px 22px;color:#ffffff;"
        "font-size:13px;font-weight:bold;text-decoration:none\">Open your Converge workspace&nbsp; →</a>"
        "</td></tr></table>"
        "<p style=\"margin:0;color:#77766d;font-size:12px;line-height:1.7\">"
        "Your recent chats stay saved in this browser. You can return any time to continue your work.</p>"
    )
    message.add_alternative(
        _email_layout("Welcome to Converge. Your four-specialist workspace is ready.", content),
        subtype="html",
    )
    return _send_email_message(message)


def _inline_markdown_for_pdf(value: str) -> str:
    safe = html.escape(value)
    safe = re.sub(r"`([^`]+)`", r"<code>\1</code>", safe)
    safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
    safe = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", safe)
    return safe


def _markdown_for_pdf(markdown: str) -> str:
    blocks: list[str] = []
    paragraph: list[str] = []
    list_type = ""
    code_lines: list[str] = []
    in_code = False

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append("<p>" + " ".join(paragraph) + "</p>")
            paragraph.clear()

    def close_list() -> None:
        nonlocal list_type
        if list_type:
            blocks.append("</ol>" if list_type == "ol" else "</ul>")
            list_type = ""

    for line in markdown.splitlines():
        if line.strip().startswith("```"):
            flush_paragraph()
            close_list()
            if in_code:
                blocks.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
                code_lines.clear()
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_lines.append(line)
            continue
        heading = re.match(r"^(#{1,3})\s+(.+)$", line)
        bullet = re.match(r"^\s*[-*]\s+(.+)$", line)
        numbered = re.match(r"^\s*\d+[.)]\s+(.+)$", line)
        if heading:
            flush_paragraph()
            close_list()
            level = len(heading.group(1))
            blocks.append(f"<h{level}>{_inline_markdown_for_pdf(heading.group(2))}</h{level}>")
        elif bullet or numbered:
            flush_paragraph()
            next_list = "ol" if numbered else "ul"
            if list_type != next_list:
                close_list()
                blocks.append(f"<{next_list}>")
                list_type = next_list
            item = (numbered or bullet).group(1)
            blocks.append("<li>" + _inline_markdown_for_pdf(item) + "</li>")
        elif not line.strip():
            flush_paragraph()
            close_list()
        else:
            close_list()
            paragraph.append(_inline_markdown_for_pdf(line.strip()))
    flush_paragraph()
    close_list()
    if code_lines:
        blocks.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
    return "".join(blocks)


def _build_answer_pdf(task: str, answer: str) -> bytes:
    if not task.strip() or len(task) > 2_000:
        raise ValueError("The question is empty or too long.")
    if not answer.strip() or len(answer) > MAX_PDF_EXPORT_CHARS:
        raise ValueError("The answer is empty or too long to export.")

    prompt_html = html.escape(task.strip())
    answer_html = _markdown_for_pdf(answer)
    document_html = (
        "<h1>Answer brief</h1>"
        "<p class=\"eyebrow\">YOUR QUESTION</p>"
        f"<div class=\"prompt\">{prompt_html}</div>"
        "<h2>The team's answer</h2>"
        f"{answer_html}"
    )
    css = (
        "body { font-family: sans-serif; font-size: 10.5pt; color: #30342c; line-height: 1.5; }"
        "h1 { margin: 0 0 18pt; color: #252923; font-family: serif; font-size: 25pt; }"
        "h2 { margin: 22pt 0 9pt; color: #9e3f30; font-family: serif; font-size: 16pt; }"
        "h3 { margin: 16pt 0 6pt; color: #30342c; font-family: sans-serif; font-size: 12pt; }"
        ".eyebrow { margin: 0 0 6pt; color: #9e3f30; font-size: 8pt; font-weight: bold; "
        "letter-spacing: 1.3pt; }"
        ".prompt { margin: 0 0 18pt; padding: 11pt; background: #f7f1e7; "
        "border-left: 3pt solid #b54330; color: #45483f; }"
        "p { margin: 6pt 0; } ul, ol { margin: 5pt 0 9pt; padding-left: 20pt; }"
        "li { margin: 3pt 0; } strong { color: #252923; }"
        "code { background: #f1ece2; font-family: monospace; color: #87392d; }"
        "pre { padding: 9pt; background: #f7f3eb; white-space: pre-wrap; }"
    )
    buffer = BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    story = pymupdf.Story(html=document_html, user_css=css)
    mediabox = pymupdf.paper_rect("a4")
    content_rect = pymupdf.Rect(52, 72, mediabox.width - 52, mediabox.height - 62)
    story.write(writer, lambda *_: (mediabox, content_rect, pymupdf.Identity))
    writer.close()

    document = pymupdf.open(stream=buffer.getvalue(), filetype="pdf")
    for page_number, page in enumerate(document, start=1):
        page.draw_circle((63, 30), 11, color=(0.71, 0.26, 0.19), fill=(0.71, 0.26, 0.19))
        page.insert_text((59, 34), "C", fontname="hebo", fontsize=12, color=(1, 1, 1))
        page.insert_text((81, 33), "CONVERGE", fontname="hebo", fontsize=9, color=(0.16, 0.18, 0.15))
        page.insert_text((154, 33), "ANSWER BRIEF", fontname="helv", fontsize=8, color=(0.48, 0.48, 0.43))
        page.draw_line((52, 48), (mediabox.width - 52, 48), color=(0.86, 0.83, 0.77), width=0.7)
        page.draw_line(
            (52, mediabox.height - 45),
            (mediabox.width - 52, mediabox.height - 45),
            color=(0.86, 0.83, 0.77),
            width=0.7,
        )
        page.insert_text(
            (52, mediabox.height - 27),
            "A clearer way to think.",
            fontname="helv",
            fontsize=8,
            color=(0.48, 0.48, 0.43),
        )
        page.insert_text(
            (mediabox.width - 76, mediabox.height - 27),
            f"{page_number} / {len(document)}",
            fontname="helv",
            fontsize=8,
            color=(0.48, 0.48, 0.43),
        )
    pdf_bytes = document.tobytes(garbage=4, deflate=True)
    document.close()
    return pdf_bytes


def _store_session(session: dict) -> str:
    now = time.time()
    session_id = secrets.token_urlsafe(32)
    session["created_at"] = now
    session["expires_at"] = now + SESSION_TTL
    with session_lock:
        for existing_id, existing in list(sessions.items()):
            if existing["expires_at"] <= now:
                del sessions[existing_id]
        if len(sessions) >= 5000:
            oldest_id = min(sessions, key=lambda existing_id: sessions[existing_id]["created_at"])
            del sessions[oldest_id]
        sessions[session_id] = session
    return session_id


def _valid_login_email(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    email = value.strip().lower()
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        return None
    return email


def _email_otp_hash(salt: str, code: str) -> str:
    return hmac.new(EMAIL_OTP_HASH_KEY, (salt + code).encode("utf-8"), hashlib.sha256).hexdigest()


def _request_email_otp(email: str, name: str, client_ip: str) -> tuple[int, str]:
    now = time.time()
    with email_otp_lock:
        for key, sent_at in list(email_otp_sends.items()):
            while sent_at and now - sent_at[0] > EMAIL_OTP_SEND_WINDOW:
                sent_at.popleft()
            if not sent_at:
                del email_otp_sends[key]
        email_sends = email_otp_sends[f"email:{email}"]
        ip_sends = email_otp_sends[f"ip:{client_ip}"]
        if len(email_sends) >= EMAIL_OTP_SEND_LIMIT or len(ip_sends) >= EMAIL_OTP_IP_SEND_LIMIT:
            return 429, "Too many sign-in codes requested. Wait a little and try again."
        email_sends.append(now)
        ip_sends.append(now)
    code = f"{secrets.randbelow(1_000_000):06d}"
    sent = _send_email_login_code(email, code)
    if sent is not True:
        status = 503 if sent is None else 502
        message = "Email sign-in is not configured. Please use Google sign-in or ask the site owner to configure SMTP."
        if sent is False:
            message = "The sign-in email could not be sent. Check the email settings and try again."
        return status, message
    salt = secrets.token_hex(16)
    with email_otp_lock:
        if len(pending_email_otps) >= 5000:
            oldest_email = min(pending_email_otps, key=lambda key: pending_email_otps[key]["created_at"])
            del pending_email_otps[oldest_email]
        pending_email_otps[email] = {
            "code_hash": _email_otp_hash(salt, code),
            "salt": salt,
            "name": name,
            "created_at": now,
            "expires_at": now + EMAIL_OTP_TTL,
            "attempts": 0,
        }
    return 202, "A sign-in code has been sent to your email."


def _consume_email_otp(email: str, code: str) -> str | None:
    now = time.time()
    with email_otp_lock:
        pending = pending_email_otps.get(email)
        if not pending or pending["expires_at"] <= now:
            pending_email_otps.pop(email, None)
            return None
        pending["attempts"] += 1
        expected = pending["code_hash"]
        actual = _email_otp_hash(pending["salt"], code)
        if not secrets.compare_digest(expected, actual):
            if pending["attempts"] >= EMAIL_OTP_MAX_ATTEMPTS:
                del pending_email_otps[email]
            return None
        del pending_email_otps[email]
        return pending["name"]


def _suggested_pdf_questions(answer: str) -> list[str]:
    lines = answer.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if re.match(r"^\s*#{1,6}\s*suggested next questions\s*$", line, re.I)),
        None,
    )
    if start is None:
        return []
    questions = []
    for line in lines[start + 1:]:
        if re.match(r"^\s*#{1,6}\s+", line):
            break
        match = re.match(r"^\s*(?:[-*•]|\d+[.)])\s+(.+?)\s*$", line)
        if match and len(match.group(1)) <= 240:
            questions.append(match.group(1))
            if len(questions) == 3:
                break
    return questions


def _exchange_google_token(form: dict[str, str]) -> dict:
    request = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=urllib.parse.urlencode(form).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.loads(response.read(64_000).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        logger.warning("Google OAuth token exchange failed with HTTP %s.", status)
        error_status = 401 if status in (400, 401) else 502
        raise GoogleIntegrationError("Google sign-in could not be completed. Please try again.", error_status) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        logger.warning("Google OAuth token exchange failed: %s", exc)
        raise GoogleIntegrationError("Google sign-in could not be completed. Please try again.", 502) from exc
    if not isinstance(result, dict):
        raise GoogleIntegrationError("Google returned an invalid sign-in response.", 502)
    return result


def _google_access_token(session_id: str, session: dict) -> str:
    if session["access_expires_at"] > time.time() + 60:
        return session["access_token"]
    refresh_token = session.get("refresh_token")
    settings = _google_settings()
    if not refresh_token or not settings:
        raise GoogleIntegrationError("Your Google Drive session expired. Sign in again to continue.", 401)
    client_id, client_secret, _ = settings
    token_result = _exchange_google_token({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    })
    access_token = token_result.get("access_token")
    expires_in = token_result.get("expires_in")
    if not isinstance(access_token, str) or not access_token or not isinstance(expires_in, int) or expires_in <= 0:
        raise GoogleIntegrationError("Google could not refresh Drive access. Sign in again and retry.", 401)
    with session_lock:
        current = sessions.get(session_id)
        if current is None:
            raise GoogleIntegrationError("Your session expired. Sign in again to continue.", 401)
        current["access_token"] = access_token
        current["access_expires_at"] = time.time() + expires_in
    return access_token


def _fetch_drive_pdf(access_token: str, file_id: str) -> tuple[str, bytes]:
    encoded_id = urllib.parse.quote(file_id, safe="")
    metadata_url = f"https://www.googleapis.com/drive/v3/files/{encoded_id}?fields=name,mimeType,size"
    metadata_request = urllib.request.Request(
        metadata_url,
        headers={"Authorization": f"Bearer {access_token}"},
    )
    try:
        with urllib.request.urlopen(metadata_request, timeout=20) as response:
            metadata = json.loads(response.read(64_000).decode("utf-8"))
        if not isinstance(metadata, dict) or metadata.get("mimeType") != "application/pdf":
            raise GoogleIntegrationError("Choose a PDF file from Google Drive.")
        size = metadata.get("size")
        if isinstance(size, str) and size.isdigit():
            size = int(size)
        if isinstance(size, int) and size > MAX_PDF_BYTES:
            raise GoogleIntegrationError("That Drive PDF is over the 8 MB upload limit.", 413)
        media_url = f"https://www.googleapis.com/drive/v3/files/{encoded_id}?alt=media"
        media_request = urllib.request.Request(
            media_url,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        with urllib.request.urlopen(media_request, timeout=30) as response:
            chunks = []
            total = 0
            while total <= MAX_PDF_BYTES:
                chunk = response.read(min(64_000, MAX_PDF_BYTES + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            data = b"".join(chunks)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        if status == 401:
            raise GoogleIntegrationError("Your Google Drive session expired. Sign in again to continue.", 401) from exc
        if status == 403:
            raise GoogleIntegrationError("Google Drive could not access that file. Choose a PDF you can open.", 403) from exc
        if status == 404:
            raise GoogleIntegrationError("That Drive PDF was not found. Choose it again and retry.", 404) from exc
        logger.warning("Google Drive PDF import failed with HTTP %s.", status)
        raise GoogleIntegrationError("Google Drive could not provide that PDF. Please retry.", 502) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        logger.warning("Google Drive PDF import failed: %s", exc)
        raise GoogleIntegrationError("Google Drive could not provide that PDF. Please retry.", 502) from exc
    if len(data) > MAX_PDF_BYTES:
        raise GoogleIntegrationError("That Drive PDF is over the 8 MB upload limit.", 413)
    if isinstance(size, int) and size != len(data):
        raise GoogleIntegrationError("Google Drive returned an incomplete PDF. Choose the file again and retry.", 502)
    if not data.startswith(b"%PDF-"):
        raise GoogleIntegrationError("Google Drive did not return a readable PDF.", 400)
    filename = metadata.get("name", "drive-document.pdf")
    if not isinstance(filename, str):
        filename = "drive-document.pdf"
    filename = "".join(character for character in filename if character.isprintable()).strip()[:100]
    return filename or "drive-document.pdf", data


def load_env_file() -> None:
    env_path = ROOT.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


class Handler(BaseHTTPRequestHandler):
    hits: dict[str, deque[float]] = defaultdict(deque)
    hit_lock = threading.Lock()

    def _secure_cookie(self) -> bool:
        redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "")
        forwarded_proto = self.headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip().lower()
        return redirect_uri.startswith("https://") or forwarded_proto == "https"

    def _set_cookie(self, name: str, value: str, max_age: int, path: str = "/") -> None:
        cookie = SimpleCookie()
        cookie[name] = value
        cookie[name]["path"] = path
        cookie[name]["max-age"] = str(max_age)
        cookie[name]["httponly"] = True
        cookie[name]["samesite"] = "Lax"
        if self._secure_cookie():
            cookie[name]["secure"] = True
        self.send_header("Set-Cookie", cookie[name].OutputString())

    def _clear_cookie(self, name: str, path: str = "/") -> None:
        self._set_cookie(name, "", 0, path)

    def _redirect(self, location: str, cookies: list[tuple[str, str, int, str]] | None = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        for name, value, max_age, path in cookies or []:
            if max_age:
                self._set_cookie(name, value, max_age, path)
            else:
                self._clear_cookie(name, path)
        self.end_headers()

    def _send_html_message(self, status: int, title: str, message: str) -> None:
        body = (
            "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>" + html.escape(title) + "</title>"
            "<body style=\"font:16px/1.6 system-ui;max-width:620px;margin:12vh auto;padding:24px;color:#242821\">"
            "<h1>" + html.escape(title) + "</h1><p>" + html.escape(message) + "</p>"
            "<a href=\"/\">Back to Converge sign-in</a></body></html>"
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _current_session(self) -> tuple[str, dict] | None:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        if not morsel:
            return None
        session_id = morsel.value
        with session_lock:
            session = sessions.get(session_id)
            if session and session["expires_at"] <= time.time():
                del sessions[session_id]
                session = None
        return (session_id, session) if session else None

    def _origin_is_same(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlsplit(origin)
        forwarded_proto = self.headers.get("X-Forwarded-Proto", "http").split(",", 1)[0].strip()
        return parsed.netloc.lower() == self.headers.get("Host", "").lower() and parsed.scheme == forwarded_proto

    def _client_ip(self) -> str:
        if os.getenv("RENDER_EXTERNAL_URL"):
            forwarded = self.headers.get("X-Forwarded-For", "").split(",")
            if forwarded[-1].strip():
                return forwarded[-1].strip()
        return self.client_address[0]

    def _start_google_login(self) -> None:
        settings = _google_settings()
        if not settings:
            self._send_html_message(
                503,
                "Google sign-in is not configured",
                "Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and GOOGLE_REDIRECT_URI in the server environment. "
                "The callback URL must end with /auth/google/callback.",
            )
            return
        client_id, _, redirect_uri = settings
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        with session_lock:
            now = time.time()
            for existing_state, flow in list(pending_oauth.items()):
                if flow["created_at"] < now - 600:
                    del pending_oauth[existing_state]
            if len(pending_oauth) >= 1000:
                pending_oauth.pop(next(iter(pending_oauth)))
            pending_oauth[state] = {
                "nonce": nonce,
                "verifier": verifier,
                "created_at": now,
            }
        query = urllib.parse.urlencode({
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": GOOGLE_SCOPES,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent select_account",
        })
        self._redirect(
            f"https://accounts.google.com/o/oauth2/v2/auth?{query}",
            [(OAUTH_STATE_COOKIE, state, 600, "/auth/google/callback")],
        )

    def _complete_google_login(self) -> None:
        settings = _google_settings()
        if not settings:
            self._send_html_message(503, "Google sign-in is not configured", "Configure the Google OAuth environment variables and try again.")
            return
        client_id, client_secret, redirect_uri = settings
        params = urllib.parse.parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        state = params.get("state", [""])[0]
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            self._send_html_message(400, "Sign-in could not be verified", "Restart Google sign-in and try again.")
            return
        state_cookie = cookie.get(OAUTH_STATE_COOKIE)
        with session_lock:
            flow = pending_oauth.pop(state, None) if state else None
        if (
            not flow
            or not state_cookie
            or not secrets.compare_digest(state, state_cookie.value)
            or flow["created_at"] < time.time() - 600
        ):
            self._send_html_message(400, "Sign-in could not be verified", "Restart Google sign-in and try again.")
            return
        if params.get("error"):
            if params["error"][0] in ("access_denied", "org_internal"):
                message = (
                    "This Google account is not currently allowed to use the app. "
                    "While the OAuth app is in Testing, the site owner must add this account as a test user. "
                    "To allow general access, the owner must publish the OAuth app and complete any required Google verification."
                )
                self._send_html_message(401, "This Google account cannot sign in yet", message)
            else:
                self._send_html_message(401, "Google sign-in was cancelled", "You can sign in again whenever you are ready.")
            return
        code = params.get("code", [""])[0]
        if not code:
            self._send_html_message(400, "Google sign-in failed", "Google did not return an authorization code. Try again.")
            return
        try:
            token_result = _exchange_google_token({
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": flow["verifier"],
            })
            token = token_result.get("id_token")
            access_token = token_result.get("access_token")
            expires_in = token_result.get("expires_in")
            if (
                not isinstance(token, str)
                or not isinstance(access_token, str)
                or not isinstance(expires_in, int)
                or expires_in <= 0
            ):
                raise GoogleIntegrationError("Google returned an incomplete sign-in response.", 502)
            claims = id_token.verify_oauth2_token(token, GoogleAuthRequest(), client_id)
            if (
                claims.get("nonce") != flow["nonce"]
                or not isinstance(claims.get("sub"), str)
                or not isinstance(claims.get("email"), str)
                or claims.get("email_verified") is not True
            ):
                raise GoogleIntegrationError("Google could not verify this account. Try signing in again.", 401)
        except GoogleIntegrationError as exc:
            self._send_html_message(exc.status, "Google sign-in failed", str(exc))
            return
        except Exception as exc:
            logger.warning("Google ID token verification failed: %s", exc)
            self._send_html_message(502, "Google sign-in failed", "Google could not verify your account. Please try again.")
            return
        name = claims.get("name")
        display_name = name.strip()[:80] if isinstance(name, str) and name.strip() else claims["email"]
        email = claims["email"].strip().lower()
        refresh_token = token_result.get("refresh_token")
        try:
            is_new_user = _register_google_user(
                claims["sub"],
                email,
                display_name,
            )
        except (sqlite3.Error, OSError) as exc:
            logger.error("Converge could not persist the Google account record (%s).", type(exc).__name__)
            self._send_html_message(
                503,
                "Sign-in is temporarily unavailable",
                "Converge could not save your account right now. Please try again shortly.",
            )
            return
        welcome_status = "returning"
        if is_new_user:
            sent = _send_welcome_email(email, display_name)
            welcome_status = "sent" if sent is True else ("not_configured" if sent is None else "failed")
        session_id = _store_session({
            "sub": claims["sub"],
            "email": email,
            "name": display_name,
            "access_token": access_token,
            "access_expires_at": time.time() + expires_in,
            "refresh_token": refresh_token if isinstance(refresh_token, str) else None,
            "welcome_status": welcome_status,
            "auth_provider": "google",
        })
        self._redirect(
            "/",
            [
                (SESSION_COOKIE, session_id, SESSION_TTL, "/"),
                (OAUTH_STATE_COOKIE, "", 0, "/auth/google/callback"),
            ],
        )

    def send_json(self, status: int, value: dict, session_id: str | None = None) -> None:
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if session_id:
            self._set_cookie(SESSION_COOKIE, session_id, SESSION_TTL)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            base_url = os.getenv("OPENAI_BASE_URL") or os.getenv("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1"
            hostname = (urlsplit(base_url).hostname or "").lower()
            model_key = os.getenv("GEMINI_API_KEY") if hostname == "generativelanguage.googleapis.com" else None
            model_key = model_key or os.getenv("OPENAI_API_KEY") or os.getenv("OPENROUTER_API_KEY") or ""
            provider = {
                "api.openai.com": "OpenAI API",
                "openrouter.ai": "OpenRouter",
                "generativelanguage.googleapis.com": "Gemini API",
            }.get(hostname, "OpenAI-compatible API")
            model = os.getenv("OPENAI_MODEL") or os.getenv("OPENROUTER_MODEL") or "gemini-2.5-flash"
            self.send_json(200, {
                "status": "ok",
                "service": "converge",
                "model_configured": bool(model_key.strip()),
                "provider": provider,
                "model": model,
            })
            return
        if path == "/privacy":
            data = (ROOT / "privacy.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=300")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/login-options":
            self.send_json(200, {
                "google": _google_settings() is not None,
                "email_otp": _email_otp_is_configured(),
            })
            return
        if path == "/auth/google/start":
            self._start_google_login()
            return
        if path == "/auth/google/callback":
            self._complete_google_login()
            return
        current = self._current_session()
        if path == "/api/session":
            if not current:
                self.send_json(401, {"error": "Sign in to continue."})
                return
            session = current[1]
            picker_config = (
                _google_picker_config()
                if session.get("auth_provider", "google") == "google"
                else None
            )
            self.send_json(200, {
                "user": {
                    "name": session["name"],
                    "email": session["email"],
                    "welcome_status": session.get("welcome_status", "returning"),
                    "auth_provider": session.get("auth_provider", "google"),
                },
                "drive_picker": {
                    "ready": picker_config is not None,
                    "api_key": picker_config[0] if picker_config else "",
                    "app_id": picker_config[1] if picker_config else "",
                },
            })
            return
        if path == "/api/drive/token":
            if not current:
                self.send_json(401, {"error": "Sign in to continue."})
                return
            if current[1].get("auth_provider", "google") != "google":
                self.send_json(403, {"error": "Sign in with Google to import a Drive PDF."})
                return
            if not _google_picker_config():
                self.send_json(503, {"error": "Google Drive Picker is not configured on this server."})
                return
            try:
                access_token = _google_access_token(current[0], current[1])
                self.send_json(200, {"access_token": access_token})
            except GoogleIntegrationError as exc:
                self.send_json(exc.status, {"error": str(exc)})
            return
        if path not in ("/", "/index.html", "/login"):
            self.send_error(404)
            return
        if not current:
            data = (ROOT / "login.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/login":
            self._redirect("/")
            return
        data = (ROOT / "index.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path not in (
            "/api/run",
            "/api/drive/import",
            "/api/export/pdf",
            "/auth/logout",
            "/auth/email/send",
            "/auth/email/verify",
        ):
            self.send_json(404, {"error": "Unknown endpoint"})
            return
        if not self._origin_is_same():
            self.send_json(403, {"error": "This request must come from the Converge website."})
            return
        if path == "/auth/logout":
            current = self._current_session()
            if current:
                with session_lock:
                    sessions.pop(current[0], None)
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self._clear_cookie(SESSION_COOKIE)
            self._clear_cookie(OAUTH_STATE_COOKIE, "/auth/google/callback")
            self.end_headers()
            return
        if path in ("/auth/email/send", "/auth/email/verify"):
            if not _email_otp_is_configured():
                self.send_json(
                    503,
                    {"error": "Email sign-in is not configured. Ask the site owner to configure SMTP."},
                )
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size < 1 or size > 4_000:
                    self.send_json(413 if size > 4_000 else 400, {"error": "Request is too large or invalid."})
                    return
                payload = json.loads(self.rfile.read(size))
            except (ValueError, json.JSONDecodeError):
                self.send_json(400, {"error": "Invalid request."})
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"error": "Invalid request."})
                return
            email = _valid_login_email(payload.get("email"))
            if not email:
                self.send_json(400, {"error": "Enter a valid email address."})
                return
            if path == "/auth/email/send":
                name = payload.get("name")
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or len(name.strip()) > 80
                    or not name.strip().isprintable()
                ):
                    self.send_json(400, {"error": "Enter your name (up to 80 characters)."})
                    return
                status, message = _request_email_otp(
                    email,
                    name.strip(),
                    self._client_ip(),
                )
                key = "message" if status == 202 else "error"
                self.send_json(status, {key: message})
                return
            code = payload.get("code")
            if not isinstance(code, str) or not re.fullmatch(r"\d{6}", code):
                self.send_json(400, {"error": "Enter the 6-digit code from your email."})
                return
            name = _consume_email_otp(email, code)
            if name is None:
                self.send_json(401, {"error": "That code is invalid or expired. Request a new one and try again."})
                return
            try:
                is_new_user = _register_email_user(email, name)
            except (sqlite3.Error, OSError) as exc:
                logger.error("Converge could not persist the email account (%s).", type(exc).__name__)
                self.send_json(503, {"error": "Sign-in is temporarily unavailable. Please try again shortly."})
                return
            welcome_status = "returning"
            if is_new_user:
                sent = _send_welcome_email(email, name)
                welcome_status = "sent" if sent is True else ("not_configured" if sent is None else "failed")
            session_id = _store_session({
                "sub": "email:" + email,
                "email": email,
                "name": name,
                "access_token": "",
                "access_expires_at": 0,
                "refresh_token": None,
                "welcome_status": welcome_status,
                "auth_provider": "email",
            })
            self.send_json(200, {
                "user": {
                    "name": name,
                    "email": email,
                    "welcome_status": welcome_status,
                    "auth_provider": "email",
                },
            }, session_id)
            return
        current = self._current_session()
        if not current:
            self.send_json(401, {"error": "Sign in to continue."})
            return
        if path == "/api/drive/import" and current[1].get("auth_provider", "google") != "google":
            self.send_json(403, {"error": "Sign in with Google to import a Drive PDF."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            max_size = 12_000_000 if path == "/api/run" else (
                500_000 if path == "/api/export/pdf" else 2_000
            )
            if size < 0 or size > max_size:
                status = 413 if size > max_size else 400
                self.send_json(status, {"error": "Request is too large or invalid."})
                return
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                self.send_json(400, {"error": "Invalid request."})
                return
            if path == "/api/drive/import":
                file_id = payload.get("file_id")
                if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", file_id):
                    self.send_json(400, {"error": "Choose a valid PDF from Google Drive."})
                    return
                access_token = _google_access_token(current[0], current[1])
                filename, data = _fetch_drive_pdf(access_token, file_id)
                self.send_json(200, {
                    "name": filename,
                    "mime": "application/pdf",
                    "data": "data:application/pdf;base64," + base64.b64encode(data).decode("ascii"),
                })
                return
            if path == "/api/export/pdf":
                task = payload.get("task")
                answer = payload.get("answer")
                if not isinstance(task, str) or not isinstance(answer, str):
                    self.send_json(400, {"error": "A question and answer are required to create a PDF."})
                    return
                try:
                    pdf_data = _build_answer_pdf(task, answer)
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                    return
                except RuntimeError as exc:
                    logger.error("Converge could not render the answer PDF (%s).", type(exc).__name__)
                    self.send_json(500, {"error": "Could not create the PDF. Please try again."})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(pdf_data)))
                self.send_header("Content-Disposition", 'attachment; filename="converge-answer.pdf"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(pdf_data)
                return
            now = time.time()
            keys = (self.client_address[0], f"user:{current[1]['sub']}")
            with self.hit_lock:
                for key in keys:
                    client_hits = self.hits[key]
                    while client_hits and now - client_hits[0] > 60:
                        client_hits.popleft()
                if any(len(self.hits[key]) >= 8 for key in keys):
                    self.send_json(429, {"error": "Too many runs in a short time. Please wait a minute and try again."})
                    return
                for key in keys:
                    self.hits[key].append(now)
            task = str(payload.get("task", "")).strip()
            options = payload.get("options", {})
            if not isinstance(options, dict):
                options = {}
            raw_team = payload.get("team")
            if raw_team is None:
                team = None
            elif (
                not isinstance(raw_team, list)
                or len(raw_team) > len(TEAM_ROLES)
                or any(not isinstance(role, str) or role not in TEAM_ROLES for role in raw_team)
                or len(set(raw_team)) != len(raw_team)
                or "Editor" not in raw_team
            ):
                self.send_json(400, {"error": "Choose valid team roles and keep the Editor enabled."})
                return
            else:
                team = raw_team
            raw_conversation = payload.get("conversation", [])
            if not isinstance(raw_conversation, list) or len(raw_conversation) > 12:
                self.send_json(400, {"error": "Conversation context is invalid or too long. Start a new chat and try again."})
                return
            conversation = []
            conversation_chars = 0
            for item in raw_conversation:
                if not isinstance(item, dict):
                    self.send_json(400, {"error": "Conversation context contains an invalid message."})
                    return
                role = item.get("role")
                content = item.get("content")
                if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
                    self.send_json(400, {"error": "Conversation context contains an invalid message."})
                    return
                content = content.strip()
                conversation_chars += len(content)
                if len(content) > 20_000 or conversation_chars > 50_000:
                    self.send_json(400, {"error": "Conversation context is too long. Start a new chat and try again."})
                    return
                conversation.append({"role": role, "content": content})
            raw_attachments = payload.get("attachments", [])
            if not isinstance(raw_attachments, list) or len(raw_attachments) > 4:
                self.send_json(400, {"error": "Attach up to 3 photos and 1 PDF per question."})
                return
            if payload.get("demo", False) and raw_attachments:
                self.send_json(400, {"error": "Turn off Sample response to let the model read photos or PDFs."})
                return
            attachments = []
            attachment_names = []
            for item in raw_attachments:
                if not isinstance(item, dict):
                    self.send_json(400, {"error": "Invalid attachment."})
                    return
                mime = str(item.get("mime", ""))
                data_url = str(item.get("data", ""))
                name = str(item.get("name", "upload"))[:100]
                if mime == "application/pdf":
                    prefix = "data:application/pdf;base64,"
                    part_type = "file"
                elif mime in ("image/jpeg", "image/png", "image/webp"):
                    prefix = f"data:{mime};base64,"
                    part_type = "image_url"
                else:
                    self.send_json(400, {"error": "Use a PDF, JPEG, PNG, or WebP image."})
                    return
                if not data_url.startswith(prefix) or len(data_url) > 8_500_000:
                    self.send_json(400, {"error": "An attachment is too large or unreadable."})
                    return
                try:
                    base64.b64decode(data_url[len(prefix):], validate=True)
                except ValueError:
                    self.send_json(400, {"error": "An attachment is not valid base64 data."})
                    return
                if part_type == "file":
                    attachments.append({"type": "file", "file": {"filename": name, "file_data": data_url}})
                else:
                    attachments.append({"type": "image_url", "image_url": {"url": data_url}})
                attachment_names.append(name)
            if not task:
                if any(item.get("type") == "file" for item in attachments):
                    task = "Read the attached PDF carefully and provide a clear summary, key points, important details, and practical next steps."
                elif attachments:
                    task = "Describe and analyze the attached image(s), and extract any useful text or important details."
                else:
                    self.send_json(400, {"error": "Please enter a task."})
                    return
            result = run_task(
                task,
                demo=bool(payload.get("demo", False)),
                options=options,
                attachments=attachments,
                conversation=conversation,
                team=team,
            )
            result["attachments"] = attachment_names
            is_pdf_question = any(item.get("type") == "file" for item in attachments)
            answer = result.get("answer", "")
            result["suggested_questions"] = (
                _suggested_pdf_questions(answer)
                if is_pdf_question and isinstance(answer, str)
                else []
            )
            self.send_json(200, result)
        except GoogleIntegrationError as exc:
            self.send_json(exc.status, {"error": str(exc)})
        except ProviderError as exc:
            self.send_json(400, {"error": str(exc)})
        except (ValueError, json.JSONDecodeError):
            self.send_json(400, {"error": "Invalid request."})

    def log_message(self, fmt: str, *args: object) -> None:
        path = urlsplit(self.path).path
        print(f"[web] {self.address_string()} - {fmt % args}".replace(self.path, path))


def main() -> None:
    load_env_file()
    host = os.getenv("AGENT_TEAM_HOST", "127.0.0.1")
    port = int(os.getenv("PORT", os.getenv("AGENT_TEAM_PORT", "8000")))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Converge is running at http://{host}:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Converge...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
