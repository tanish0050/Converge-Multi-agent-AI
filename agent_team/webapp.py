"""Local browser interface for the agent team."""

import json
import base64
import os
import hmac
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .llm import ProviderError
from .orchestrator import run_task

ROOT = Path(__file__).resolve().parent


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
    def send_json(self, status: int, value: dict) -> None:
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            model_key = os.getenv("OPENAI_API_KEY") or os.getenv("OPENROUTER_API_KEY") or ""
            self.send_json(200, {"status": "ok", "service": "agent-team", "model_configured": bool(model_key.strip())})
            return
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        data = (ROOT / "index.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        if self.path != "/api/run":
            self.send_json(404, {"error": "Unknown endpoint"})
            return
        try:
            access_key = os.getenv("AGENT_TEAM_ACCESS_KEY", "")
            if access_key and not hmac.compare_digest(self.headers.get("X-Access-Key", ""), access_key):
                self.send_json(401, {"error": "This workspace needs its access passphrase. Add it in Response settings."})
                return
            now = time.time()
            with self.hit_lock:
                client_hits = self.hits[self.client_address[0]]
                while client_hits and now - client_hits[0] > 60:
                    client_hits.popleft()
                if len(client_hits) >= 8:
                    self.send_json(429, {"error": "Too many runs in a short time. Please wait a minute and try again."})
                    return
                client_hits.append(now)
            size = int(self.headers.get("Content-Length", "0"))
            if size > 12_000_000:
                self.send_json(413, {"error": "Attachments are too large. Try a smaller photo or PDF."})
                return
            payload = json.loads(self.rfile.read(size))
            task = str(payload.get("task", "")).strip()
            options = payload.get("options", {})
            if not isinstance(options, dict):
                options = {}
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
            result = run_task(task, demo=bool(payload.get("demo", False)), options=options, attachments=attachments)
            result["attachments"] = attachment_names
            self.send_json(200, result)
        except ProviderError as exc:
            self.send_json(400, {"error": str(exc)})
        except (ValueError, json.JSONDecodeError):
            self.send_json(400, {"error": "Invalid request."})

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[web] {self.address_string()} - {fmt % args}")


def main() -> None:
    load_env_file()
    host = os.getenv("AGENT_TEAM_HOST", "127.0.0.1")
    port = int(os.getenv("PORT", os.getenv("AGENT_TEAM_PORT", "8000")))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Agent Team is running at http://{host}:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Agent Team server...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
