"""Minimal OpenAI-compatible chat completion client using the stdlib."""

import json
import os
import base64
import io
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

try:
    import pymupdf as fitz
except ImportError:
    fitz = None


logger = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class PDFExtraction:
    text: str
    page_count: int
    pages_without_text: tuple[int, ...]
    truncated: bool


PDF_TEXT_LIMIT = 300_000
PDF_OUTPUT_TOKEN_LIMIT = 8192
PDF_ANALYSIS_INSTRUCTIONS = (
    "PDF response rules:\n"
    "- Cover every page in its original order. Use a `### Page N` heading for each page.\n"
    "- Under each page, write 2–4 clear bullet points that explain the content in simple terms, not just copy it. "
    "For long PDFs, keep bullets concise but do not skip pages.\n"
    "- Preserve key details, names, figures, units, formulas, tables, and code accurately; identify the source page.\n"
    "- If a page has no readable text, say so and do not guess its contents.\n"
    "- Finish with a short overall summary and any limitations. Never claim complete coverage if pages were unavailable.\n"
    "- End with `### Suggested next questions` and exactly three short, specific questions grounded in this PDF.\n\n"
)


def _max_output_tokens(detail: str, has_pdf: bool, page_count: int | None) -> int:
    base = 1400 if detail == "Quick read" else (4000 if detail == "In depth" else 2200)
    if not has_pdf:
        return base
    if page_count is None:
        return max(base, 5000)
    return min(PDF_OUTPUT_TOKEN_LIMIT, max(base, page_count * 300))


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


def _extract_pdf_text(data_url: str, filename: str) -> PDFExtraction | None:
    header, separator, data = data_url.partition(",")
    if not separator or "application/pdf" not in header:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
        page_text: list[tuple[int, str]] = []
        pages_without_text: list[int] = []
        if fitz is not None:
            document = fitz.open(stream=raw, filetype="pdf")
            try:
                page_count = len(document)
                for index, page in enumerate(document, start=1):
                    text = (page.get_text("text") or "").strip()
                    if not text:
                        pages_without_text.append(index)
                        text = "[No selectable text was extracted. Inspect this page in the original PDF.]"
                    page_text.append((index, text))
            finally:
                document.close()
        elif PdfReader is not None:
            reader = PdfReader(io.BytesIO(raw), strict=False)
            page_count = len(reader.pages)
            for index, page in enumerate(reader.pages, start=1):
                text = (page.extract_text() or "").strip()
                if not text:
                    pages_without_text.append(index)
                    text = "[No selectable text was extracted. Inspect this page in the original PDF.]"
                page_text.append((index, text))
        else:
            logger.warning("PDF text extraction is unavailable; the original PDF will be sent for provider-side reading.")
            return None
        if not page_count:
            return None
        prefix = f"Extracted text from PDF '{filename}' across {page_count} pages:\n\n"
        blocks = [f"[Page {number}]\n{text}" for number, text in page_text]
        body = "\n\n".join(blocks)
        truncated = len(prefix) + len(body) > PDF_TEXT_LIMIT
        if truncated:
            page_budget = (PDF_TEXT_LIMIT - len(prefix) - 2 * max(0, page_count - 1)) // page_count
            truncation_marker = "\n[Page text shortened; inspect the original PDF for full details.]\n"
            if page_budget < 72:
                body = "\n\n".join(
                    f"[Page {number}]\n[Text omitted due to document size; original PDF attached.]"
                    for number, _ in page_text
                )
            else:
                shortened = []
                for number, text in page_text:
                    page_header = f"[Page {number}]\n"
                    if len(page_header) + len(text) <= page_budget:
                        shortened.append(page_header + text)
                        continue
                    content_budget = max(0, page_budget - len(page_header) - len(truncation_marker))
                    start_length = content_budget // 2
                    end_length = content_budget - start_length
                    excerpt = text[:start_length] + truncation_marker
                    if end_length:
                        excerpt += text[-end_length:]
                    shortened.append(page_header + excerpt)
                body = "\n\n".join(shortened)
        extracted = prefix + body
        if len(extracted) > PDF_TEXT_LIMIT:
            extracted = prefix + (
                f"Text extraction exceeded the {PDF_TEXT_LIMIT}-character context limit. "
                "The original PDF is attached for full-page review."
            )
            truncated = True
        return PDFExtraction(extracted, page_count, tuple(pages_without_text), truncated)
    except Exception as exc:
        logger.warning("PDF text extraction failed; the original PDF will be sent for provider-side reading: %s", exc)
        return None


def _complete_gemini_with_attachments(
    api_key: str,
    base_url: str,
    model: str,
    system: str,
    prompt: str,
    attachments: list[dict],
    detail: str,
    pdf_page_count: int | None,
) -> str:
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
    parts = [{"text": prompt}]
    for item in attachments:
        if item.get("type") == "text":
            text = item.get("text")
            if not isinstance(text, str) or not text:
                raise ProviderError("An extracted PDF page could not be read.")
            parts.append({"text": text})
            continue
        if item.get("type") == "file":
            data_url = item.get("file", {}).get("file_data", "")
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
            "max_output_tokens": _max_output_tokens(detail, True, pdf_page_count),
        },
    }
    request = urllib.request.Request(
        endpoint, data=json.dumps(payload_data).encode("utf-8"),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            result = json.loads(response.read().decode("utf-8"))
        candidates = result.get("candidates", [])
        if any(candidate.get("finishReason") == "MAX_TOKENS" for candidate in candidates):
            raise ProviderError("The PDF answer reached the model's output limit. Split the PDF into smaller files and try again.")
        text = "\n".join(
            part.get("text", "")
            for candidate in candidates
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
    base_url = (os.getenv("OPENAI_BASE_URL") or os.getenv("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/")
    hostname = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    api_key = (
        os.getenv("GEMINI_API_KEY") if hostname == "generativelanguage.googleapis.com" else None
    ) or os.getenv("OPENAI_API_KEY") or os.getenv("OPENROUTER_API_KEY") or ""
    api_key = api_key.strip()
    if not api_key:
        key_name = "GEMINI_API_KEY" if hostname == "generativelanguage.googleapis.com" else "OPENAI_API_KEY"
        raise ProviderError(f"No model API key is configured. Add {key_name} to the server environment, restart/redeploy, then switch off Sample run.")
    model = os.getenv("OPENAI_MODEL") or os.getenv("OPENROUTER_MODEL") or "gemini-2.5-flash"
    has_pdf = bool(attachments and any(part.get("type") == "file" for part in attachments))
    prepared_attachments = []
    pdf_extractions: list[PDFExtraction | None] = []
    for item in attachments or []:
        if item.get("type") == "file":
            file_info = item.get("file", {})
            extraction = _extract_pdf_text(
                file_info.get("file_data", ""),
                file_info.get("filename", "document.pdf"),
            )
            pdf_extractions.append(extraction)
            if extraction:
                prepared_attachments.append({"type": "text", "text": extraction.text})
                if extraction.pages_without_text or extraction.truncated:
                    prepared_attachments.append(item)
            else:
                prepared_attachments.append(item)
        else:
            prepared_attachments.append(item)
    pdf_page_count = (
        sum(extraction.page_count for extraction in pdf_extractions if extraction is not None)
        if pdf_extractions and all(extraction is not None for extraction in pdf_extractions)
        else None
    )
    if has_pdf:
        prompt = PDF_ANALYSIS_INSTRUCTIONS + prompt
        if pdf_page_count is not None:
            prompt += f"\n\nThe uploaded PDF has {pdf_page_count} pages. Include every page from Page 1 through Page {pdf_page_count}."
    output_tokens = _max_output_tokens(detail, has_pdf, pdf_page_count)
    has_native_pdf = any(item.get("type") == "file" for item in prepared_attachments)
    if has_pdf and urllib.parse.urlsplit(base_url).hostname == "generativelanguage.googleapis.com":
        return _complete_gemini_with_attachments(
            api_key, base_url, model, system, prompt, prepared_attachments, detail, pdf_page_count,
        )
    if attachments and "api.openai.com" in base_url:
        parts = [{"type": "input_text", "text": prompt}]
        for item in prepared_attachments:
            if item.get("type") == "image_url":
                parts.append({"type": "input_image", "image_url": item["image_url"]["url"], "detail": "low" if detail == "Quick read" else "auto"})
            elif item.get("type") == "text":
                parts.append({"type": "input_text", "text": item["text"]})
            elif item.get("type") == "file":
                file_info = item["file"]
                parts.append({"type": "input_file", "filename": file_info["filename"], "file_data": file_info["file_data"], "detail": "low" if detail == "Quick read" else "auto"})
        responses_payload = {
            "model": model,
            "instructions": system,
            "input": [{"role": "user", "content": parts}],
            "max_output_tokens": output_tokens,
        }
        request = urllib.request.Request(
            f"{base_url}/responses", data=json.dumps(responses_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                result = json.loads(response.read().decode("utf-8"))
            if (
                result.get("status") == "incomplete"
                and (result.get("incomplete_details") or {}).get("reason") == "max_output_tokens"
            ):
                raise ProviderError("The PDF answer reached the model's output limit. Split the PDF into smaller files and try again.")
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
        content = [{"type": "text", "text": prompt}, *prepared_attachments]
    payload_data = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
        "temperature": 0.4,
        "max_tokens": output_tokens,
    }
    if "openrouter.ai" in base_url:
        payload_data["provider"] = {"sort": {"by": "throughput"}}
    if has_native_pdf and "openrouter.ai" in base_url:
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
        choice = result["choices"][0]
        if has_pdf and choice.get("finish_reason") == "length":
            raise ProviderError("The PDF answer reached the model's output limit. Split the PDF into smaller files and try again.")
        return choice["message"]["content"].strip()
    except urllib.error.HTTPError as exc:
        raise _provider_http_error(exc) from exc
    except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as exc:
        raise ProviderError(f"Model request failed: {exc}") from exc
