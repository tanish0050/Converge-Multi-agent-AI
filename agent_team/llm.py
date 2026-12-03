"""Minimal OpenAI-compatible chat completion client using the stdlib."""

import json
import os
import base64
import io
import urllib.error
import urllib.parse
import urllib.request

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

try:
    import pymupdf as fitz
except ImportError:
    fitz = None


class ProviderError(RuntimeError):
    pass


def _provider_http_error(exc: urllib.error.HTTPError) -> ProviderError:
    raw = exc.read().decode("utf-8", errors="replace")[:3000]
    try:
        payload = json.loads(raw)
        info = payload.get("error", payload)
        message = info.get("message", "") if isinstance(info, dict) else str(info)
        code = info.get("code", "") if isinstance(info, dict) else ""
        error_type = info.get("type", "") if isinstance(info, dict) else ""
    except (ValueError, AttributeError):
        message, code, error_type = raw, "", ""
    detail = ": ".join(part for part in (str(code), str(error_type), str(message)) if part)
    if exc.code == 429:
        if "insufficient_quota" in detail or "billing" in detail.lower() or "quota" in detail.lower():
            return ProviderError(f"API quota or credits are unavailable. Check OpenAI API billing and usage limits. Provider: {detail or 'HTTP 429'}")
        return ProviderError(f"API rate limit reached. Wait briefly or use Fast answer (one request); check your model's rate limits. Provider: {detail or 'HTTP 429'}")
    return ProviderError(f"Model provider returned HTTP {exc.code}. {detail}".strip())


def _extract_pdf_text(data_url: str, filename: str) -> tuple[str, int] | None:
    header, separator, data = data_url.partition(",")
    if not separator or "application/pdf" not in header:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
        page_text: list[str] = []
        if fitz is not None:
            document = fitz.open(stream=raw, filetype="pdf")
            for index, page in enumerate(document, start=1):
                text = (page.get_text("text") or "").strip()
                if text:
                    page_text.append(f"[Page {index}]\n{text}")
            page_count = len(document)
            document.close()
        elif PdfReader is not None:
            reader = PdfReader(io.BytesIO(raw), strict=False)
            page_count = len(reader.pages)
            for index, page in enumerate(reader.pages, start=1):
                text = (page.extract_text() or "").strip()
                if text:
                    page_text.append(f"[Page {index}]\n{text}")
        else:
            return None
        extracted = "\n\n".join(page_text).strip()
        if not extracted:
            return None
        if len(extracted) > 300_000:
            extracted = extracted[:300_000] + "\n[Document text truncated for the model context]"
        return f"Extracted text from PDF '{filename}' across {page_count} pages:\n\n{extracted}", page_count
    except Exception:
        return None


def _complete_gemini_with_attachments(api_key: str, base_url: str, model: str, system: str, prompt: str,
                                     attachments: list[dict], detail: str) -> str:
    parsed_url = urllib.parse.urlsplit(base_url)
    api_path = parsed_url.path.rstrip("/")
    if api_path.endswith("/openai"):
        api_path = api_path[:-len("/openai")]
    if not api_path.endswith("/v1beta"):
        api_path = f"{api_path}/v1beta" if api_path else "/v1beta"
    model_path = model.removeprefix("models/")
    endpoint = urllib.parse.urlunsplit((
        parsed_url.scheme, parsed_url.netloc,
        f"{api_path}/models/{urllib.parse.quote(model_path, safe='')}:generateContent", "", "",
    ))
    prompt = (
        "Read the complete provided document, including every page. "
        "Do not summarize only the first page or only a few sections. "
        "Before finalizing, make a page-by-page content pass and cover the important material from all pages. "
        "Organize the answer by page ranges or sections only when that makes the document clearer. "
        "State page numbers for important claims and preserve equations, code, labels, and technical notation exactly. "
        "If text is unclear or extraction may be incomplete, say what is uncertain rather than inventing details.\n\n"
        + prompt
    )
    parts = [{"text": prompt}]
    for item in attachments:
        if item.get("type") == "file":
            data_url = item.get("file", {}).get("file_data", "")
            filename = item.get("file", {}).get("filename", "document.pdf")
            extracted = _extract_pdf_text(data_url, filename)
            if extracted:
                document_text, page_count = extracted
                parts.append({"text": document_text})
                parts.append({"text": f"The PDF contains {page_count} pages. Base your answer on all {page_count} pages."})
                continue
        elif item.get("type") == "image_url":
            data_url = item.get("image_url", {}).get("url", "")
        else:
            raise ProviderError("An attachment format is not supported by Gemini.")
        header, separator, data = data_url.partition(",")
        if not separator or not header.startswith("data:") or ";base64" not in header:
            raise ProviderError("An attachment could not be read as base64 data.")
        mime_type = header[5:].split(";", 1)[0]
        parts.append({"inline_data": {"mime_type": mime_type, "data": data}})
    payload_data = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generation_config": {
            "temperature": 0.4,
            "max_output_tokens": 1400 if detail == "Quick read" else (4000 if detail == "In depth" else 2200),
        },
    }
    request = urllib.request.Request(
        endpoint, data=json.dumps(payload_data).encode("utf-8"),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            result = json.loads(response.read().decode("utf-8"))
        text = "\n".join(
            part.get("text", "")
            for candidate in result.get("candidates", [])
            for part in candidate.get("content", {}).get("parts", [])
            if part.get("text")
        )
        if not text:
            raise ProviderError("The model returned no text. Check the selected model and try again.")
        return text.strip()
    except urllib.error.HTTPError as exc:
        raise _provider_http_error(exc) from exc
    except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as exc:
        raise ProviderError(f"Model request failed: {exc}") from exc


def complete(system: str, prompt: str, attachments: list[dict] | None = None, detail: str = "Balanced") -> str:
    api_key = (os.getenv("OPENAI_API_KEY") or os.getenv("OPENROUTER_API_KEY") or "").strip()
    if not api_key:
        raise ProviderError("No OpenAI API key is configured. Add OPENAI_API_KEY to your local .env file or Render environment, restart/redeploy, then switch off Sample run.")
    base_url = (os.getenv("OPENAI_BASE_URL") or os.getenv("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/")
    model = os.getenv("OPENAI_MODEL") or os.getenv("OPENROUTER_MODEL") or "gemini-2.5-flash"
    has_pdf = attachments and any(part.get("type") == "file" for part in attachments)
    if has_pdf and urllib.parse.urlsplit(base_url).hostname == "generativelanguage.googleapis.com":
        return _complete_gemini_with_attachments(api_key, base_url, model, system, prompt, attachments, detail)
    if attachments and "api.openai.com" in base_url:
        parts = [{"type": "input_text", "text": prompt}]
        for item in attachments:
            if item.get("type") == "image_url":
                parts.append({"type": "input_image", "image_url": item["image_url"]["url"], "detail": "low" if detail == "Quick read" else "auto"})
            elif item.get("type") == "file":
                file_info = item["file"]
                parts.append({"type": "input_file", "filename": file_info["filename"], "file_data": file_info["file_data"], "detail": "low" if detail == "Quick read" else "auto"})
        responses_payload = {
            "model": model,
            "instructions": system,
            "input": [{"role": "user", "content": parts}],
            "max_output_tokens": 1400 if detail == "Quick read" else (4000 if detail == "In depth" else 2200),
        }
        request = urllib.request.Request(
            f"{base_url}/responses", data=json.dumps(responses_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                result = json.loads(response.read().decode("utf-8"))
            text = result.get("output_text")
            if not text:
                text = "\n".join(
                    part.get("text", "") for item in result.get("output", [])
                    for part in item.get("content", []) if part.get("type") == "output_text"
                )
            if not text:
                raise ProviderError("The model returned no text. Check the selected model and try again.")
            return text.strip()
        except urllib.error.HTTPError as exc:
            raise _provider_http_error(exc) from exc
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as exc:
            raise ProviderError(f"Model request failed: {exc}") from exc
    content: str | list[dict] = prompt
    if attachments:
        content = [{"type": "text", "text": prompt}, *attachments]
    payload_data = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
        "temperature": 0.4,
        "max_tokens": 1400 if detail == "Quick read" else (4000 if detail == "In depth" else 2200),
    }
    if "openrouter.ai" in base_url:
        payload_data["provider"] = {"sort": {"by": "throughput"}}
    if has_pdf and "openrouter.ai" in base_url:
        payload_data["plugins"] = [{"id": "file-parser", "pdf": {"engine": "cloudflare-ai"}}]
    payload = json.dumps(payload_data).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/chat/completions", data=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            result = json.loads(response.read().decode("utf-8"))
        return result["choices"][0]["message"]["content"].strip()
    except urllib.error.HTTPError as exc:
        raise _provider_http_error(exc) from exc
    except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as exc:
        raise ProviderError(f"Model request failed: {exc}") from exc
