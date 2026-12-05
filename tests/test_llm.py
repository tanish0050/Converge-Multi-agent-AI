import base64
import json
import unittest
from unittest.mock import Mock, patch

import fitz

from agent_team.llm import ProviderError, _extract_pdf_text, complete


def _pdf_data_url(page_texts: list[str]) -> str:
    document = fitz.open()
    for text in page_texts:
        page = document.new_page()
        if text:
            page.insert_text((72, 72), text)
    raw_pdf = document.tobytes()
    document.close()
    return "data:application/pdf;base64," + base64.b64encode(raw_pdf).decode("ascii")


class GeminiPdfRequestTests(unittest.TestCase):
    @patch.dict("os.environ", {
        "GEMINI_API_KEY": "test-key",
        "OPENAI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "OPENAI_MODEL": "gemini-2.5-flash",
    }, clear=True)
    @patch("agent_team.llm.urllib.request.urlopen")
    def test_pdf_uses_gemini_native_document_input(self, urlopen):
        response = Mock()
        response.read.return_value = json.dumps({
            "candidates": [{"content": {"parts": [{"text": "PDF answer"}]}}],
        }).encode("utf-8")
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        urlopen.return_value = context
        data_url = _pdf_data_url([""])

        answer = complete(
            "System instruction",
            "Summarize this document",
            attachments=[{
                "type": "file",
                "file": {
                    "filename": "report.pdf",
                    "file_data": data_url,
                },
            }],
        )

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data)
        parts = payload["contents"][0]["parts"]
        self.assertEqual(answer, "PDF answer")
        self.assertEqual(
            request.full_url,
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
        )
        self.assertIn("[Page 1]", parts[1]["text"])
        self.assertEqual(parts[2], {
            "inline_data": {"mime_type": "application/pdf", "data": data_url.partition(",")[2]},
        })
        self.assertNotIn("plugins", payload)
        self.assertEqual(request.get_header("X-goog-api-key"), "test-key")

    @patch.dict("os.environ", {
        "OPENAI_API_KEY": "test-key",
        "OPENAI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "OPENAI_MODEL": "gemini-2.5-flash",
    }, clear=True)
    @patch("agent_team.llm.urllib.request.urlopen")
    def test_text_pdf_is_sent_with_all_page_markers_and_page_sized_budget(self, urlopen):
        response = Mock()
        response.read.return_value = json.dumps({
            "candidates": [{"content": {"parts": [{"text": "Page-by-page answer"}]}}],
        }).encode("utf-8")
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        urlopen.return_value = context

        page_texts = [f"Unique fact for page {number}" for number in range(1, 7)]
        answer = complete(
            "System instruction",
            "Explain this document",
            attachments=[{
                "type": "file",
                "file": {
                    "filename": "report.pdf",
                    "file_data": _pdf_data_url(page_texts),
                },
            }],
            detail="Quick read",
        )

        payload = json.loads(urlopen.call_args.args[0].data)
        parts = payload["contents"][0]["parts"]
        self.assertEqual(answer, "Page-by-page answer")
        self.assertIn("### Page N", parts[0]["text"])
        self.assertIn("Page 1 through Page 6", parts[0]["text"])
        self.assertEqual(payload["generation_config"]["max_output_tokens"], 1800)
        self.assertEqual(len(parts), 2)
        for number, fact in enumerate(page_texts, start=1):
            self.assertIn(f"[Page {number}]", parts[1]["text"])
            self.assertIn(fact, parts[1]["text"])

    @patch.dict("os.environ", {
        "OPENAI_API_KEY": "test-key",
        "OPENAI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "OPENAI_MODEL": "gemini-2.5-flash",
    }, clear=True)
    @patch("agent_team.llm.urllib.request.urlopen")
    def test_pdf_with_unextractable_page_keeps_original_for_ocr(self, urlopen):
        response = Mock()
        response.read.return_value = json.dumps({
            "candidates": [{"content": {"parts": [{"text": "Page-by-page answer"}]}}],
        }).encode("utf-8")
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        urlopen.return_value = context
        data_url = _pdf_data_url(["First page text", "", "Third page text"])

        extraction = _extract_pdf_text(data_url, "mixed.pdf")
        answer = complete(
            "System instruction",
            "Explain this document",
            attachments=[{
                "type": "file",
                "file": {"filename": "mixed.pdf", "file_data": data_url},
            }],
        )

        parts = json.loads(urlopen.call_args.args[0].data)["contents"][0]["parts"]
        self.assertEqual(answer, "Page-by-page answer")
        self.assertIsNotNone(extraction)
        self.assertEqual(extraction.pages_without_text, (2,))
        self.assertIn("[Page 2]", parts[1]["text"])
        self.assertIn("No selectable text", parts[1]["text"])
        self.assertEqual(parts[2]["inline_data"]["mime_type"], "application/pdf")

    @patch.dict("os.environ", {
        "OPENAI_API_KEY": "test-key",
        "OPENAI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "OPENAI_MODEL": "gemini-2.5-flash",
    }, clear=True)
    @patch("agent_team.llm.urllib.request.urlopen")
    def test_truncated_pdf_answer_is_reported_instead_of_returned_as_complete(self, urlopen):
        response = Mock()
        response.read.return_value = json.dumps({
            "candidates": [{
                "finishReason": "MAX_TOKENS",
                "content": {"parts": [{"text": "Partial answer"}]},
            }],
        }).encode("utf-8")
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        urlopen.return_value = context

        with self.assertRaisesRegex(ProviderError, "output limit"):
            complete(
                "System instruction",
                "Explain this document",
                attachments=[{
                    "type": "file",
                    "file": {
                        "filename": "report.pdf",
                        "file_data": _pdf_data_url(["A page with readable text"]),
                    },
                }],
            )


class OpenAIPdfRequestTests(unittest.TestCase):
    @patch.dict("os.environ", {
        "OPENAI_API_KEY": "test-key",
        "OPENAI_BASE_URL": "https://api.openai.com/v1",
        "OPENAI_MODEL": "gpt-4o-mini",
    }, clear=True)
    @patch("agent_team.llm.urllib.request.urlopen")
    def test_openai_responses_request_includes_page_by_page_pdf_text(self, urlopen):
        response = Mock()
        response.read.return_value = json.dumps({"output_text": "Page-by-page answer"}).encode("utf-8")
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        urlopen.return_value = context
        page_texts = ["First page unique fact", "Second page unique fact"]

        answer = complete(
            "System instruction",
            "Explain this document",
            attachments=[{
                "type": "file",
                "file": {
                    "filename": "report.pdf",
                    "file_data": _pdf_data_url(page_texts),
                },
            }],
        )

        payload = json.loads(urlopen.call_args.args[0].data)
        content = payload["input"][0]["content"]
        self.assertEqual(answer, "Page-by-page answer")
        self.assertEqual(len(content), 2)
        self.assertIn("### Page N", content[0]["text"])
        self.assertEqual(content[1]["type"], "input_text")
        self.assertIn("[Page 1]", content[1]["text"])
        self.assertIn("[Page 2]", content[1]["text"])
        self.assertEqual(payload["max_output_tokens"], 2200)


class OpenRouterPdfRequestTests(unittest.TestCase):
    @patch.dict("os.environ", {
        "OPENAI_API_KEY": "test-key",
        "OPENAI_BASE_URL": "https://openrouter.ai/api/v1",
        "OPENAI_MODEL": "openai/gpt-4o-mini",
    }, clear=True)
    @patch("agent_team.llm.urllib.request.urlopen")
    def test_scanned_pdf_keeps_original_for_openrouter_parser(self, urlopen):
        response = Mock()
        response.read.return_value = json.dumps({
            "choices": [{
                "message": {"content": "Page-by-page answer"},
                "finish_reason": "stop",
            }],
        }).encode("utf-8")
        context = Mock()
        context.__enter__ = Mock(return_value=response)
        context.__exit__ = Mock(return_value=False)
        urlopen.return_value = context

        answer = complete(
            "System instruction",
            "Explain this document",
            attachments=[{
                "type": "file",
                "file": {
                    "filename": "scan.pdf",
                    "file_data": _pdf_data_url([""]),
                },
            }],
        )

        payload = json.loads(urlopen.call_args.args[0].data)
        user_content = payload["messages"][1]["content"]
        self.assertEqual(answer, "Page-by-page answer")
        self.assertIn("### Page N", user_content[0]["text"])
        self.assertIn("No selectable text", user_content[1]["text"])
        self.assertEqual(user_content[2]["type"], "file")
        self.assertEqual(payload["plugins"], [{"id": "file-parser", "pdf": {"engine": "cloudflare-ai"}}])


if __name__ == "__main__":
    unittest.main()
