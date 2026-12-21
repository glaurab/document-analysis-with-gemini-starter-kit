"""Prompt and schema consolidation with Gemini Neon via local ADC (offline tests)."""

import io
import json
import unittest
from unittest import mock

from helpers import example_answers

from docwizard import answers as answers_mod
from docwizard import catalog, schemas, synthesizer


class SynthesizerTest(unittest.TestCase):
    def test_meta_prompt_includes_reference_example_and_user_brief(self):
        for task in catalog.TASK_KEYS:
            answers = answers_mod.default_answers(project="demo-project")
            answers_mod.set_task(answers, task)
            answers["languages"] = ["English", "Arabic"]
            answers["documents"]["description"] = "Custom natural-language brief for " + task
            answers["documents"]["notes"] = "Keep original codes."
            meta = synthesizer.build_meta_prompt(answers)
            self.assertIn("Custom natural-language brief for " + task, meta)
            self.assertIn("Keep original codes.", meta)
            self.assertIn('"right_to_left_languages_present": true', meta)
            self.assertIn("Reference prompt example", meta)

    def test_meta_prompt_for_decisions_api_omits_json_formatting_instructions(self):
        answers = answers_mod.default_answers(project="demo-project")
        answers_mod.set_task(answers, "classify", classify_api="decisions")
        self.assertEqual(answers["model"], "gemini-decision-2")
        self.assertEqual(answers["thinking_level"], "default")
        answers["documents"]["description"] = "Invoices and receipts."
        meta = synthesizer.build_meta_prompt(answers)
        self.assertIn("Decisions API (gemini-decision-2)", meta)
        self.assertIn("without asking for JSON output", meta)
        self.assertIn("criteria", meta)

        schema = synthesizer.meta_schema("classify", api="decisions")
        self.assertIn("1 to 3 short sentences", schema["properties"]["prompt"]["description"])
        self.assertIn("Do NOT list categories here or ask for JSON output",
                      schema["properties"]["prompt"]["description"])

        captured = {}

        def fake_call(meta_prompt, response_schema, project):
            captured["schema"] = response_schema
            return json.dumps({
                "domain": "Accounting",
                "items": [{"name": "Invoice", "description": "Shows Invoice # and total due."}],
                "prompt": "Classify into the matching category or Unknown.",
            })

        result = synthesizer.consolidate(answers, caller=fake_call)
        self.assertTrue(result.used_gemini)
        self.assertIn("Decisions API choice criterion",
                      captured["schema"]["properties"]["items"]["items"]["properties"]["description"]["description"])

    def test_consolidate_ocr_sets_gemini_prompt(self):
        answers = answers_mod.default_answers(project="demo-project")
        answers_mod.set_task(answers, "ocr")
        answers["documents"]["description"] = "Handwritten French medical prescriptions."

        def fake_call(meta_prompt, schema, project):
            self.assertEqual(project, "demo-project")
            self.assertEqual(schema["required"], ["prompt"])
            return json.dumps({"prompt": "System Persona: OCR archivist for French prescriptions."})

        result = synthesizer.consolidate(answers, caller=fake_call)
        self.assertTrue(result.used_gemini)
        self.assertEqual(result.model, "gemini-4-neon")
        self.assertEqual(result.warning, "")
        self.assertEqual(answers["prompt"], "System Persona: OCR archivist for French prescriptions.")
        self.assertEqual(answers["prompt_source"], "gemini")

    def test_consolidate_extract_sanitizes_fields_and_builds_valid_schema(self):
        answers = answers_mod.merge_with_defaults({
            "task": "extract",
            "languages": ["French", "English"],
            "documents": {
                "context": "French supplier invoice",
                "description": "Extract supplier, VAT number, currency (EUR/USD), signed box, signature date if signed.",
            },
            "deployment": {"project_id": "demo-project", "iap_members": ["user:me@example.com"]},
        })

        def fake_call(meta_prompt, schema, project):
            return json.dumps({
                "document_name": "French Supplier Invoice",
                "issuer": "",
                "fields": [
                    {"name": "Supplier Name", "type": "text", "description": "Legal supplier name.",
                     "choices": [], "only_if": ""},
                    {"name": "Supplier Name", "type": "text", "description": "Duplicate name.",
                     "choices": [], "only_if": ""},
                    {"name": "currency", "type": "choice", "description": "Invoice currency.",
                     "choices": ["EUR", "USD"], "only_if": ""},
                    {"name": "bad_choice", "type": "choice", "description": "Only one option.",
                     "choices": ["only_one"], "only_if": ""},
                    {"name": "is_signed", "type": "checkbox", "description": "True if signed.",
                     "choices": [], "only_if": ""},
                    {"name": "signature_date", "type": "date", "description": "Date next to signature.",
                     "choices": [], "only_if": "is_signed"},
                    {"name": "orphan_cond", "type": "text", "description": "Bad condition.",
                     "choices": [], "only_if": "nonexistent_box"},
                ],
                "prompt": "Role: Verbatim invoice extraction expert.",
            })

        result = synthesizer.consolidate(answers, caller=fake_call)
        self.assertTrue(result.used_gemini)
        self.assertEqual(answers["prompt_source"], "gemini")
        fields = {f["name"]: f for f in answers["extraction"]["fields"]}
        self.assertIn("supplier_name", fields)
        self.assertIn("supplier_name_2", fields)
        self.assertEqual(fields["currency"]["type"], "choice")
        # A choice field with fewer than 2 values is downgraded safely to text.
        self.assertEqual(fields["bad_choice"]["type"], "text")
        self.assertEqual(fields["signature_date"]["only_if"], "is_signed")
        self.assertEqual(fields["orphan_cond"]["only_if"], "")
        self.assertEqual(answers_mod.validate(answers), [])
        built = schemas.build_schema(answers)
        self.assertIn("supplier_name", built["properties"])

    def test_consolidate_labels_strips_reserved_unknown_and_duplicates(self):
        answers = answers_mod.merge_with_defaults({
            "task": "split",
            "languages": ["English"],
            "documents": {"description": "Invoices, contracts, and receipts."},
            "deployment": {"project_id": "demo-project", "iap_members": ["user:me@example.com"]},
        })

        def fake_call(meta_prompt, schema, project):
            return json.dumps({
                "domain": "Business packets",
                "items": [
                    {"name": "Invoice", "description": "Supplier invoice."},
                    {"name": "invoice", "description": "Duplicate case-insensitive."},
                    {"name": "Unknown", "description": "Reserved label."},
                    {"name": "Purchase Order!", "description": "Buyer order."},
                ],
                "prompt": "Role: Splitting specialist.",
            })

        result = synthesizer.consolidate(answers, caller=fake_call)
        self.assertTrue(result.used_gemini)
        names = [item["name"] for item in answers["labels"]["items"]]
        self.assertEqual(names, ["Invoice", "PurchaseOrder"])
        self.assertEqual(answers_mod.validate(answers), [])
        schema = schemas.build_schema(answers)
        self.assertEqual(schema["items"]["properties"]["document_type"]["enum"],
                         ["Invoice", "PurchaseOrder", "Unknown"])

    def test_consolidate_falls_back_gracefully_without_project_or_on_error(self):
        answers = example_answers("ocr", project_id="your-project-id")
        with mock.patch.object(synthesizer.gcloud, "default_project", return_value=None), \
                mock.patch.object(synthesizer.gcloud, "adc_quota_project", return_value=None), \
                mock.patch.dict(synthesizer.os.environ, {}, clear=True):
            result = synthesizer.consolidate(answers)
        self.assertFalse(result.used_gemini)
        self.assertIn("No Google Cloud project", result.warning)
        self.assertTrue(result.prompt)

        answers = example_answers("ocr", project_id="demo-project")
        def boom(*args):
            raise synthesizer.SynthesisError("403 PERMISSION_DENIED")

        result = synthesizer.consolidate(answers, caller=boom)
        self.assertFalse(result.used_gemini)
        self.assertIn("403 PERMISSION_DENIED", result.warning)
        self.assertIn("gcloud auth application-default login", result.warning)

        # A stale Gemini prompt from an earlier brief is cleared on fallback so Step 3
        # shows the built-in template instead of a contradictory "Consolidated" banner.
        answers["prompt"] = "Stale Gemini prompt"
        answers["prompt_source"] = "gemini"
        result = synthesizer.consolidate(answers, caller=boom)
        self.assertFalse(result.used_gemini)
        self.assertEqual(answers["prompt"], "")
        self.assertEqual(answers["prompt_source"], "")
        self.assertIn("built-in template", result.warning)

        # A manually edited prompt is preserved if regeneration fails offline.
        answers["prompt"] = "My hand-edited prompt"
        answers["prompt_source"] = "edited"
        result = synthesizer.consolidate(answers, caller=boom)
        self.assertFalse(result.used_gemini)
        self.assertEqual(answers["prompt"], "My hand-edited prompt")
        self.assertEqual(answers["prompt_source"], "edited")
        self.assertIn("Keeping your edited prompt", result.warning)

    def test_rest_fallback_uses_adc_bearer_token_and_uppercases_schema_types(self):
        schema = synthesizer.meta_schema("ocr")
        rest = synthesizer._rest_schema(schema)
        self.assertEqual(rest["type"], "OBJECT")
        self.assertEqual(rest["properties"]["prompt"]["type"], "STRING")

        fake_body = json.dumps({
            "candidates": [{"content": {"parts": [{"text": "{\"prompt\": \"OK\"}"}]}}]
        }).encode("utf-8")

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        captured = {}
        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            captured["user_project"] = req.get_header("X-goog-user-project")
            return FakeResp(fake_body)

        with mock.patch.object(synthesizer.gcloud, "adc_access_token", return_value=("tok-123", "")), \
                mock.patch.object(synthesizer.urllib.request, "urlopen", side_effect=fake_urlopen):
            text = synthesizer._call_with_rest("meta", schema, "demo-project")
        self.assertEqual(json.loads(text), {"prompt": "OK"})
        self.assertIn("/projects/demo-project/locations/global/publishers/google/models/gemini-4-neon:generateContent",
                      captured["url"])
        self.assertEqual(captured["auth"], "Bearer tok-123")
        self.assertEqual(captured["user_project"], "demo-project")

    def test_resolve_project_prefers_adc_quota_project_over_gcloud_default(self):
        answers = example_answers("ocr", project_id="your-project-id")
        with mock.patch.object(synthesizer.gcloud, "adc_quota_project", return_value="quota-project"), \
                mock.patch.object(synthesizer.gcloud, "default_project", return_value="other-project"), \
                mock.patch.dict(synthesizer.os.environ, {}, clear=True):
            self.assertEqual(synthesizer.resolve_project(answers), "quota-project")

    def test_http_error_extracts_clean_message_and_consolidate_names_project(self):
        schema = synthesizer.meta_schema("ocr")
        err_body = json.dumps({
            "error": {"code": 403, "message": "Agent Platform API is disabled in other-project."}
        }).encode("utf-8")
        http_err = synthesizer.urllib.error.HTTPError(
            "https://example.com", 403, "Forbidden", {}, io.BytesIO(err_body),
        )
        with mock.patch.object(synthesizer.gcloud, "adc_access_token", return_value=("tok", "")), \
                mock.patch.object(synthesizer.urllib.request, "urlopen", side_effect=http_err):
            with self.assertRaises(synthesizer.SynthesisError) as ctx:
                synthesizer._call_with_rest("meta", schema, "other-project")
        self.assertIn("HTTP 403: Agent Platform API is disabled in other-project.", str(ctx.exception))

        answers = example_answers("ocr", project_id="other-project")
        def fail(*args):
            raise synthesizer.SynthesisError("HTTP 403: disabled")
        res = synthesizer.consolidate(answers, caller=fail)
        self.assertFalse(res.used_gemini)
        self.assertIn('Tried project "other-project"', res.warning)


if __name__ == "__main__":
    unittest.main()
