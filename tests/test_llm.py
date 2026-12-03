import json
import unittest
from unittest.mock import Mock, patch

from agent_team.llm import complete


class GeminiPdfRequestTests(unittest.TestCase):
    @patch.dict("os.environ", {
        "OPENAI_API_KEY": "test-key",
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

        answer = complete(
            "System instruction",
            "Summarize this document",
            attachments=[{
                "type": "file",
                "file": {
                    "filename": "report.pdf",
                    "file_data": "data:application/pdf;base64,JVBERi0xLjQ=",
                },
            }],
        )

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(answer, "PDF answer")
        self.assertEqual(
            request.full_url,
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
        )
        self.assertEqual(payload["contents"][0]["parts"][1], {
            "inline_data": {"mime_type": "application/pdf", "data": "JVBERi0xLjQ="},
        })
        self.assertNotIn("plugins", payload)
        self.assertEqual(request.get_header("X-goog-api-key"), "test-key")


if __name__ == "__main__":
    unittest.main()
